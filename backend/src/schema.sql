CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS productos (
    id                 BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sku                TEXT NOT NULL UNIQUE,
    nombre             TEXT NOT NULL,
    marca              TEXT,
    categoria          TEXT,
    descripcion_limpia TEXT,
    precio_actual      NUMERIC(12,2) CHECK (precio_actual > 0),
    -- 384 dimensiones: el tamaño habitual de los modelos pequeños que corren en CPU.
    embedding          vector(384),
    creado_en          TIMESTAMPTZ NOT NULL DEFAULT now(),
    actualizado_en     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ejecuciones_etl (
    id                 BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    archivo            TEXT NOT NULL,
    iniciado_en        TIMESTAMPTZ NOT NULL DEFAULT now(),
    finalizado_en      TIMESTAMPTZ,
    estado             TEXT NOT NULL DEFAULT 'en_curso' CHECK (estado IN ('en_curso', 'ok', 'error')),
    filas_leidas       INTEGER,
    filas_rechazadas   INTEGER,
    filas_duplicadas   INTEGER,
    anomalias          INTEGER,
    historial_cambiado INTEGER,
    mensaje_error      TEXT
);

CREATE TABLE IF NOT EXISTS historial_precios (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    producto_id     BIGINT NOT NULL REFERENCES productos (id) ON DELETE CASCADE,
    fecha           DATE NOT NULL,
    precio          NUMERIC(12,2),          -- NULL si el valor de origen no es un número
    precio_original TEXT,
    es_anomalia     BOOLEAN NOT NULL,
    motivo          TEXT,
    variacion_pct   NUMERIC(14,2),
    ejecucion_id    BIGINT NOT NULL REFERENCES ejecuciones_etl (id),
    UNIQUE (producto_id, fecha)             -- clave de idempotencia e índice por producto y fecha
);

CREATE INDEX IF NOT EXISTS idx_productos_categoria ON productos (categoria);
CREATE INDEX IF NOT EXISTS idx_historial_anomalias ON historial_precios (fecha) WHERE es_anomalia;
CREATE INDEX IF NOT EXISTS idx_ejecuciones_inicio ON ejecuciones_etl (iniciado_en DESC);
