"""API REST de PricePulse.

Arranque (desde backend/): uv run uvicorn main:app --app-dir src --reload --reload-dir src
"""

import logging
import os
import secrets
import shutil
import tempfile
import time
from pathlib import Path
from typing import Annotated, Any

import polars as pl
import psycopg
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from psycopg.rows import dict_row

from db import ENV_PATH, conectar
from etl import ejecutar

# Tope de subida: el ETL carga el CSV completo en memoria.
MAX_BYTES_CSV = 10 * 1024 * 1024

log = logging.getLogger("uvicorn.error")
load_dotenv(ENV_PATH)

app = FastAPI(title="PricePulse API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    # En local vale cualquier puerto; los dominios publicados (Vercel) van en CORS_ORIGINS.
    allow_origins=[o.strip().rstrip("/") for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()],
    allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


@app.exception_handler(psycopg.Error)
def error_de_base_de_datos(request: Request, error: psycopg.Error) -> JSONResponse:
    # El detalle queda en el log: puede revelar datos de la conexión o del esquema.
    log.error("Error de base de datos en %s: %s", request.url.path, error)
    return JSONResponse(status_code=503, content={"detail": "Error de base de datos"})


@app.get("/health")
def health() -> JSONResponse:
    inicio = time.perf_counter()
    try:
        with conectar() as conn:
            conn.execute("SELECT 1")
        estado, base, codigo = "ok", "ok", 200
    except (psycopg.Error, RuntimeError) as error:
        log.error("Health check fallido: %s", error)
        estado, base, codigo = "error", "sin_conexion", 503
    latencia = round((time.perf_counter() - inicio) * 1000, 2)
    return JSONResponse(
        status_code=codigo,
        content={"estado": estado, "base_de_datos": base, "latencia_ms": latencia},
    )


cabecera_clave = APIKeyHeader(name="X-API-Key", auto_error=False)


def exigir_clave(clave: Annotated[str | None, Depends(cabecera_clave)]) -> None:
    esperada = os.getenv("INGEST_API_KEY", "")
    # Sin clave configurada la subida queda cerrada, nunca abierta.
    if not esperada:
        raise HTTPException(503, "La subida está desactivada: falta INGEST_API_KEY en el servidor")
    if not secrets.compare_digest((clave or "").encode(), esperada.encode()):
        raise HTTPException(401, "Clave de subida incorrecta")


@app.post("/api/v1/ingest", dependencies=[Depends(exigir_clave)])
def ingest(file: UploadFile) -> dict[str, Any]:
    # Solo se conserva el nombre base: el que envía el cliente no es de fiar.
    nombre = Path(file.filename or "").name
    if Path(nombre).suffix.lower() != ".csv":
        raise HTTPException(415, "El archivo debe tener extensión .csv")
    if (file.size or 0) > MAX_BYTES_CSV:
        raise HTTPException(413, f"El CSV supera {MAX_BYTES_CSV // (1024 * 1024)} MB")

    with tempfile.TemporaryDirectory() as carpeta:
        ruta = Path(carpeta) / f"{Path(nombre).stem[:100]}.csv"
        with ruta.open("wb") as destino:
            shutil.copyfileobj(file.file, destino)
        try:
            resumen = ejecutar(ruta)
        except (ValueError, pl.exceptions.PolarsError) as error:
            raise HTTPException(422, f"CSV no válido: {str(error).splitlines()[0]}") from error

    return {
        "archivo": ruta.name,
        "filas_procesadas": resumen["filas_leidas"],
        "filas_insertadas": resumen["historial_insertado"],
        "anomalias_detectadas": resumen["anomalias"],
        "filas_rechazadas": resumen["filas_rechazadas"],
        "filas_duplicadas": resumen["filas_duplicadas"],
        "historial_cambiado": resumen["historial_cambiado"],
    }


def _sin_tildes(expresion: str) -> str:
    return f"translate(lower({expresion}), 'áéíóúü', 'aeiouu')"


@app.get("/api/v1/productos/buscar")
def buscar_productos(
    q: Annotated[str | None, Query(max_length=100)] = None,
    precio_min: Annotated[float | None, Query(ge=0, allow_inf_nan=False)] = None,
    precio_max: Annotated[float | None, Query(ge=0, allow_inf_nan=False)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> dict[str, Any]:
    if precio_min is not None and precio_max is not None and precio_min > precio_max:
        raise HTTPException(422, "precio_min no puede ser mayor que precio_max")

    # Los fragmentos SQL son fijos; los valores del usuario viajan siempre como parámetros.
    condiciones, parametros = ["TRUE"], {"limit": limit, "offset": offset}
    if q and q.strip():
        texto = "concat_ws(' ', sku, nombre, marca, categoria, descripcion_limpia)"
        condiciones.append(f"{_sin_tildes(texto)} LIKE {_sin_tildes('%(patron)s::text')}")
        literal = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        parametros["patron"] = f"%{literal}%"
    if precio_min is not None:
        condiciones.append("precio_actual >= %(precio_min)s::numeric")
        parametros["precio_min"] = precio_min
    if precio_max is not None:
        condiciones.append("precio_actual <= %(precio_max)s::numeric")
        parametros["precio_max"] = precio_max
    donde = " AND ".join(condiciones)

    with conectar() as conn:
        cur = conn.cursor(row_factory=dict_row)
        total = cur.execute(
            f"SELECT count(*) AS total FROM productos WHERE {donde}", parametros
        ).fetchone()["total"]
        items = cur.execute(
            f"""
            SELECT sku, nombre, marca, categoria, descripcion_limpia AS descripcion,
                   precio_actual::float8 AS precio_actual
            FROM productos WHERE {donde}
            ORDER BY nombre, sku LIMIT %(limit)s OFFSET %(offset)s
            """,
            parametros,
        ).fetchall()
    return {"total": total, "limit": limit, "offset": offset, "items": items}


@app.get("/api/v1/analytics/anomalias")
def analitica_anomalias(
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> dict[str, Any]:
    """Resumen global y productos con anomalías (paginados por producto)."""
    with conectar() as conn:
        cur = conn.cursor(row_factory=dict_row)
        resumen = cur.execute(
            """
            SELECT (SELECT count(*) FROM productos) AS total_productos,
                   count(*) AS total_anomalias,
                   count(DISTINCT producto_id) AS productos_con_anomalias
            FROM historial_precios WHERE es_anomalia
            """
        ).fetchone()
        resumen["ultima_ejecucion"] = cur.execute(
            """
            SELECT id, archivo, estado, iniciado_en, finalizado_en, filas_leidas, anomalias
            FROM ejecuciones_etl ORDER BY iniciado_en DESC, id DESC LIMIT 1
            """
        ).fetchone()
        productos = cur.execute(
            """
            SELECT p.sku, p.nombre, p.precio_actual::float8 AS precio_actual,
                   json_agg(json_build_object(
                       'fecha', h.fecha, 'precio', h.precio,
                       'precio_original', h.precio_original, 'motivo', h.motivo,
                       'variacion_pct', h.variacion_pct
                   ) ORDER BY h.fecha DESC) AS anomalias
            FROM productos p JOIN historial_precios h ON h.producto_id = p.id
            WHERE h.es_anomalia
            GROUP BY p.id
            ORDER BY max(h.fecha) DESC, p.sku
            LIMIT %s OFFSET %s
            """,
            (limit, offset),
        ).fetchall()
    return {"resumen": resumen, "limit": limit, "offset": offset, "productos": productos}
