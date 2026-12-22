"""ETL idempotente: CSV sucio -> limpieza con Polars -> PostgreSQL.

Uso: uv run python src/etl.py [ruta.csv]
"""

import sys
from pathlib import Path

import polars as pl

from db import conectar

BASE = Path(__file__).resolve().parents[1]
CSV_POR_DEFECTO = BASE / "data" / "catalogo_sucio.csv"
ESQUEMA = Path(__file__).with_name("schema.sql")

COLUMNAS = ("sku", "nombre", "marca", "categoria", "descripcion", "precio", "fecha")
UMBRAL_VARIACION = 25.0  # en porcentaje
PATRON_PRECIO = r"^-?\d{1,9}([.,]\d{1,2})?$"  # admite coma decimal, no separador de miles
ESQUEMA_HISTORIAL = {
    "sku": pl.String,
    "fecha": pl.Date,
    "precio": pl.Float64,
    "precio_original": pl.String,
}


def limpiar(ruta: Path) -> tuple[pl.DataFrame, dict[str, int]]:
    """Normaliza textos, descarta filas inservibles y deja una observación por (sku, fecha)."""
    # Todo se lee como texto para decidir aquí qué es válido.
    crudo = pl.read_csv(ruta, infer_schema=False)
    faltan = set(COLUMNAS) - set(crudo.columns)
    if faltan:
        raise ValueError(f"Faltan columnas en el CSV: {', '.join(sorted(faltan))}")

    texto = crudo.select(
        pl.col(c)
        .str.replace_all(r"<[^>]+>", " ")
        .str.replace_all(r"\s+", " ")
        .str.strip_chars()
        .replace("", None)
        for c in COLUMNAS
    )
    validas = texto.with_columns(
        pl.col("sku").str.to_uppercase(),
        pl.col("categoria").str.to_lowercase(),
        pl.col("fecha").str.to_date("%Y-%m-%d", strict=False),
        pl.col("precio").alias("precio_original"),
        pl.when(pl.col("precio").str.contains(PATRON_PRECIO))
        .then(pl.col("precio").str.replace(",", ".").cast(pl.Float64, strict=False))
        .alias("precio"),
    ).drop_nulls(["sku", "nombre", "fecha"])

    # Ante dos filas del mismo producto y día, manda la última del archivo.
    unicas = validas.unique(["sku", "fecha"], keep="last", maintain_order=True)
    conteo = {
        "filas_leidas": crudo.height,
        "filas_rechazadas": crudo.height - validas.height,
        "filas_duplicadas": validas.height - unicas.height,
    }
    return unicas, conteo


def evaluar(historial: pl.DataFrame) -> pl.DataFrame:
    """Marca anomalías comparando cada precio con el último precio aceptado del producto."""
    referencia: dict[str, float] = {}
    filas = []
    # Recorrido secuencial: la referencia depende de qué filas anteriores se aceptaron.
    for fila in historial.sort("sku", "fecha").iter_rows(named=True):
        precio, previo = fila["precio"], referencia.get(fila["sku"])
        motivo, variacion = None, None
        if precio is None:
            motivo = "precio_nulo" if fila["precio_original"] is None else "precio_no_numerico"
        elif precio <= 0:
            motivo = "precio_no_positivo"
        else:
            if previo is not None:
                variacion = round((precio - previo) / previo * 100, 2)
            if variacion is not None and abs(variacion) > UMBRAL_VARIACION:
                motivo = "subida_brusca" if variacion > 0 else "bajada_brusca"
            else:
                referencia[fila["sku"]] = precio
        filas.append(
            fila | {"es_anomalia": motivo is not None, "motivo": motivo, "variacion_pct": variacion}
        )
    return pl.DataFrame(
        filas,
        schema=ESQUEMA_HISTORIAL
        | {"es_anomalia": pl.Boolean, "motivo": pl.String, "variacion_pct": pl.Float64},
    )


def cargar(conn, limpio: pl.DataFrame, ejecucion_id: int) -> dict[str, int]:
    """Guarda productos e historial. Debe llamarse dentro de una transacción."""
    cur = conn.cursor()
    # Evita que dos ejecuciones simultáneas calculen sobre el mismo historial.
    cur.execute("SELECT pg_advisory_xact_lock(hashtext('pricepulse_etl'))")

    # Atributos más recientes no nulos de cada producto.
    productos = limpio.sort("fecha", maintain_order=True).group_by("sku", maintain_order=True).agg(
        pl.col(c).drop_nulls().last() for c in ("nombre", "marca", "categoria", "descripcion")
    )
    cur.executemany(
        """
        INSERT INTO productos AS p (sku, nombre, marca, categoria, descripcion_limpia)
        VALUES (%(sku)s, %(nombre)s, %(marca)s, %(categoria)s, %(descripcion)s)
        ON CONFLICT (sku) DO UPDATE SET
            nombre = EXCLUDED.nombre,
            marca = COALESCE(EXCLUDED.marca, p.marca),
            categoria = COALESCE(EXCLUDED.categoria, p.categoria),
            descripcion_limpia = COALESCE(EXCLUDED.descripcion_limpia, p.descripcion_limpia),
            -- El embedding deja de valer si cambia el texto del que se calculó.
            embedding = CASE WHEN (p.nombre, p.descripcion_limpia) IS DISTINCT FROM
                    (EXCLUDED.nombre, COALESCE(EXCLUDED.descripcion_limpia, p.descripcion_limpia))
                THEN NULL ELSE p.embedding END,
            actualizado_en = now()
        WHERE (p.nombre, p.marca, p.categoria, p.descripcion_limpia) IS DISTINCT FROM
              (EXCLUDED.nombre, COALESCE(EXCLUDED.marca, p.marca),
               COALESCE(EXCLUDED.categoria, p.categoria),
               COALESCE(EXCLUDED.descripcion_limpia, p.descripcion_limpia))
        """,
        productos.to_dicts(),
    )

    skus = productos["sku"].to_list()
    cur.execute("SELECT sku, id FROM productos WHERE sku = ANY(%s)", (skus,))
    ids = dict(cur.fetchall())

    cur.execute(
        """
        SELECT p.sku, h.fecha, h.precio::float8, h.precio_original
        FROM historial_precios h JOIN productos p ON p.id = h.producto_id
        WHERE p.sku = ANY(%s)
        """,
        (skus,),
    )
    previo = pl.DataFrame(cur.fetchall(), schema=ESQUEMA_HISTORIAL, orient="row")
    nuevo = limpio.select(ESQUEMA_HISTORIAL.keys())
    insertadas = nuevo.join(previo, on=["sku", "fecha"], how="anti").height
    # Se reevalúa toda la serie: así un dato atrasado corrige las marcas posteriores.
    serie = evaluar(pl.concat([previo.join(nuevo, on=["sku", "fecha"], how="anti"), nuevo]))

    cur.executemany(
        """
        INSERT INTO historial_precios AS h (producto_id, fecha, precio, precio_original,
            es_anomalia, motivo, variacion_pct, ejecucion_id)
        VALUES (%(producto_id)s, %(fecha)s, %(precio)s, %(precio_original)s,
            %(es_anomalia)s, %(motivo)s, %(variacion_pct)s, %(ejecucion_id)s)
        ON CONFLICT (producto_id, fecha) DO UPDATE SET
            precio = EXCLUDED.precio,
            precio_original = EXCLUDED.precio_original,
            es_anomalia = EXCLUDED.es_anomalia,
            motivo = EXCLUDED.motivo,
            variacion_pct = EXCLUDED.variacion_pct,
            ejecucion_id = EXCLUDED.ejecucion_id
        WHERE (h.precio, h.precio_original, h.es_anomalia, h.motivo, h.variacion_pct)
            IS DISTINCT FROM (EXCLUDED.precio, EXCLUDED.precio_original, EXCLUDED.es_anomalia,
                              EXCLUDED.motivo, EXCLUDED.variacion_pct)
        """,
        [f | {"producto_id": ids[f["sku"]], "ejecucion_id": ejecucion_id} for f in serie.to_dicts()],
    )
    cambiadas = max(cur.rowcount, 0)

    cur.execute(
        """
        UPDATE productos p SET precio_actual = u.precio, actualizado_en = now()
        FROM (
            SELECT p2.id, (
                SELECT h.precio FROM historial_precios h
                WHERE h.producto_id = p2.id AND NOT h.es_anomalia
                ORDER BY h.fecha DESC LIMIT 1
            ) AS precio
            FROM productos p2 WHERE p2.sku = ANY(%s)
        ) u
        WHERE p.id = u.id AND p.precio_actual IS DISTINCT FROM u.precio
        """,
        (skus,),
    )

    # Anomalías presentes en las observaciones de este archivo.
    anomalias = serie.join(nuevo, on=["sku", "fecha"], how="semi")["es_anomalia"].sum()
    return {
        "anomalias": int(anomalias),
        "historial_insertado": insertadas,
        "historial_cambiado": cambiadas,
    }


def ejecutar(ruta: Path) -> dict[str, int]:
    with conectar() as conn:
        with conn.transaction():
            conn.execute(ESQUEMA.read_text(encoding="utf-8"))
        # Se registra fuera de la transacción de carga para conservar también los fallos.
        ejecucion_id = conn.execute(
            "INSERT INTO ejecuciones_etl (archivo) VALUES (%s) RETURNING id", (ruta.name,)
        ).fetchone()[0]
        try:
            with conn.transaction():
                limpio, resumen = limpiar(ruta)
                resumen |= cargar(conn, limpio, ejecucion_id)
                conn.execute(
                    """
                    UPDATE ejecuciones_etl SET estado = 'ok', finalizado_en = clock_timestamp(),
                        filas_leidas = %(filas_leidas)s, filas_rechazadas = %(filas_rechazadas)s,
                        filas_duplicadas = %(filas_duplicadas)s, anomalias = %(anomalias)s,
                        historial_cambiado = %(historial_cambiado)s
                    WHERE id = %(id)s
                    """,
                    resumen | {"id": ejecucion_id},
                )
        except Exception as error:
            conn.execute(
                "UPDATE ejecuciones_etl SET estado = 'error', finalizado_en = clock_timestamp(), "
                "mensaje_error = %s WHERE id = %s",
                (str(error)[:500], ejecucion_id),
            )
            raise
    return resumen


if __name__ == "__main__":
    ruta = Path(sys.argv[1]) if len(sys.argv) > 1 else CSV_POR_DEFECTO
    print(ejecutar(ruta))
