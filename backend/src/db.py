"""Conexión a PostgreSQL: DATABASE_URL (Render) o las variables DB_* (local)."""

import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv

ENV_PATH = Path(__file__).resolve().parents[1] / ".env"
VARIABLES = ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD")


def conectar() -> psycopg.Connection:
    """Abre una conexión en autocommit; las transacciones se declaran de forma explícita."""
    # Las variables ya definidas en el entorno tienen prioridad sobre el archivo.
    load_dotenv(ENV_PATH)
    url = os.getenv("DATABASE_URL")
    if url:
        return psycopg.connect(url, connect_timeout=5, autocommit=True)
    faltan = [v for v in VARIABLES if not os.getenv(v)]
    if faltan:
        raise RuntimeError(f"Define DATABASE_URL o las variables que faltan: {', '.join(faltan)}")
    return psycopg.connect(
        host=os.environ["DB_HOST"],
        port=os.environ["DB_PORT"],
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        connect_timeout=5,
        autocommit=True,
    )
