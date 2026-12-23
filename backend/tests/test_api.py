"""Pruebas de la API contra el PostgreSQL local, sin dejar rastro.

Cada prueba crea un esquema temporal dentro de una transacción que siempre se revierte,
así que no lee ni modifica las tablas reales.
"""

from contextlib import nullcontext

import psycopg
import pytest
from fastapi.testclient import TestClient

import etl
import main

CLAVE = "clave-de-prueba"

CSV = """sku,nombre,marca,categoria,descripcion,precio,fecha
T-1,Portátil Prueba,Acme,Portátiles,Equipo ligero,100.00,2026-01-01
T-1,Portátil Prueba,Acme,Portátiles,Equipo ligero,200.00,2026-01-02
T-2,Monitor 100%,Acme,Monitores,Panel IPS,300.00,2026-01-01
"""


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("INGEST_API_KEY", CLAVE)
    with etl.conectar() as conn, conn.transaction(force_rollback=True):
        conn.execute("CREATE SCHEMA pricepulse_test")
        conn.execute("SET LOCAL search_path TO pricepulse_test, public")
        conn.execute(etl.ESQUEMA.read_text(encoding="utf-8"))
        # La API y el ETL reutilizan esta conexión sin cerrarla.
        for modulo in (main, etl):
            monkeypatch.setattr(modulo, "conectar", lambda: nullcontext(conn))
        yield TestClient(main.app)


def subir(client, contenido=CSV, nombre="prueba.csv", clave=CLAVE):
    cabeceras = {"X-API-Key": clave} if clave else {}
    return client.post(
        "/api/v1/ingest", files={"file": (nombre, contenido, "text/csv")}, headers=cabeceras
    )


@pytest.mark.parametrize("clave", [None, "otra", CLAVE + "x"])
def test_ingest_exige_clave(client, clave):
    assert subir(client, clave=clave).status_code == 401


def test_ingest_desactivado_sin_clave_configurada(client, monkeypatch):
    monkeypatch.delenv("INGEST_API_KEY")
    assert subir(client).status_code == 503


def test_health(client):
    respuesta = client.get("/health")
    assert respuesta.status_code == 200
    assert respuesta.json()["estado"] == "ok"
    assert respuesta.json()["latencia_ms"] >= 0


def test_health_sin_base_de_datos(monkeypatch):
    def fallar():
        raise psycopg.OperationalError("sin conexión")

    monkeypatch.setattr(main, "conectar", fallar)
    respuesta = TestClient(main.app).get("/health")
    assert respuesta.status_code == 503
    assert respuesta.json()["estado"] == "error"


def test_ingest_es_idempotente(client):
    primera = subir(client).json()
    assert primera["filas_procesadas"] == 3
    assert primera["filas_insertadas"] == 3
    assert primera["anomalias_detectadas"] == 1
    assert subir(client).json()["filas_insertadas"] == 0


@pytest.mark.parametrize(
    ("contenido", "nombre", "codigo"),
    [("a,b\n1,2\n", "x.csv", 422), ("", "x.csv", 422), (CSV, "x.txt", 415)],
)
def test_ingest_rechaza_archivos_no_validos(client, contenido, nombre, codigo):
    assert subir(client, contenido, nombre).status_code == codigo


@pytest.mark.parametrize(
    ("parametros", "skus"),
    [
        ({}, ["T-2", "T-1"]),
        ({"q": "portatil"}, ["T-1"]),
        ({"q": "PORTÁTIL"}, ["T-1"]),
        ({"q": "100%"}, ["T-2"]),
        ({"q": "_"}, []),
        ({"q": "' OR 1=1 --"}, []),
        ({"precio_min": 150}, ["T-2"]),
        ({"precio_max": 100}, ["T-1"]),
        ({"limit": 1, "offset": 1}, ["T-1"]),
    ],
)
def test_busqueda(client, parametros, skus):
    subir(client)
    respuesta = client.get("/api/v1/productos/buscar", params=parametros)
    assert respuesta.status_code == 200
    assert [p["sku"] for p in respuesta.json()["items"]] == skus


@pytest.mark.parametrize(
    "parametros", [{"precio_min": 10, "precio_max": 5}, {"limit": 0}, {"offset": -1}]
)
def test_busqueda_parametros_no_validos(client, parametros):
    assert client.get("/api/v1/productos/buscar", params=parametros).status_code == 422


def test_anomalias(client):
    subir(client)
    cuerpo = client.get("/api/v1/analytics/anomalias").json()
    assert cuerpo["resumen"]["total_productos"] == 2
    assert cuerpo["resumen"]["total_anomalias"] == 1
    assert cuerpo["resumen"]["ultima_ejecucion"]["estado"] == "ok"
    (producto,) = cuerpo["productos"]
    assert producto["sku"] == "T-1"
    assert producto["precio_actual"] == 100.0
    assert producto["anomalias"][0]["motivo"] == "subida_brusca"


def test_anomalias_sin_datos(client):
    cuerpo = client.get("/api/v1/analytics/anomalias").json()
    assert cuerpo["resumen"]["ultima_ejecucion"] is None
    assert cuerpo["productos"] == []


def test_cors(client):
    local = client.get("/health", headers={"Origin": "http://localhost:5500"})
    assert local.headers["access-control-allow-origin"] == "http://localhost:5500"
    ajeno = client.get("/health", headers={"Origin": "https://ejemplo.invalid"})
    assert "access-control-allow-origin" not in ajeno.headers
