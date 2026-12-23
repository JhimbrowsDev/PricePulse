# PricePulse

Proyecto de portafolio: motor de inteligencia de precios y catálogo (búsqueda semántica como mejora futura).

## Arquitectura (monorepo)

| Ruta | Contenido |
| --- | --- |
| `backend/` | Python con `uv`: API FastAPI y ETL con Polars (`src/`), tests con `pytest` (`tests/`), CSVs de prueba (`data/`) |
| `frontend/` | Web estática: HTML + Tailwind CSS (CDN) + Vanilla JS |
| `docs/` | Documentación |
| `bruno/` | Colección de pruebas HTTP |

- Base de datos: PostgreSQL 17 + `pgvector`. En local, el contenedor `pg_aislado`.
- Despliegue: backend y BBDD en Render (raíz `backend/`), frontend y portafolio en Vercel (raíz `frontend/`), conectados por GitHub.

## Entorno

- Kali Linux (base Debian), **8 GB de RAM**, sin GPU dedicada.
- Procesar datos por lotes o en modo lazy/streaming de Polars; no cargar datasets grandes completos en memoria.
- Modelos de embeddings: pequeños y ejecutables en CPU, o vía API externa.
- Evitar servicios y dependencias pesadas.

## Reglas de `uv`

- Prohibido `pip` (global o dentro del venv) y `sudo pip`.
- Ejecutar desde `backend/`: `uv add <paquete>`, `uv add --dev <paquete>`, `uv sync`, `uv run <comando>`.
- Versionar `pyproject.toml` y `uv.lock`; nunca `.venv/`.

## Reglas de `docker compose`

- Usar `docker compose` (v2), nunca `docker-compose`.
- La BBDD local es `pg_aislado`: no crear otro PostgreSQL ni borrar el contenedor o sus volúmenes (`down -v`, `volume rm`) sin permiso explícito.
- No levantar ni detener contenedores sin que la fase en curso lo requiera.
- Las credenciales van en `.env` (ignorado); en el repositorio solo `.env.example`.

## Frontend

- Sin `node_modules`, bundlers ni frameworks: archivos estáticos servidos tal cual.

## Forma de trabajo

Avanzar una fase por turno y no empezar la siguiente sin que se pida.

## Fases

- [x] Fase 1: Cimientos, estructura del monorepo y Git
- [x] Fase 2: Base de datos e ingesta ETL con Polars
- [x] Fase 3: API FastAPI
- [x] Fase 4: Frontend estático
- [ ] Fase 5: Despliegue (Render + Vercel)

Mejora opcional futura, fuera de las fases: búsqueda semántica (embeddings + `pgvector`).

## Backend: datos y ETL

- `backend/` no se empaqueta (`package = false`); los módulos viven planos en `src/`.
- `src/db.py` (conexión desde `.env`), `src/schema.sql` (esquema idempotente), `src/etl.py` (`uv run python src/etl.py [csv]`).
- Local: base `pricepulse` en `pg_aislado`; el compose está en `~/infra/postgres/`, fuera del repositorio.
- Anomalía: precio inválido o variación >25% frente al último precio aceptado. No actualiza `precio_actual`.
- `productos.embedding` es `vector(384)` y está vacío mientras no se aborde la búsqueda semántica.

## Backend: API

- `src/main.py`; desde `backend/`: `uv run uvicorn main:app --app-dir src --reload --reload-dir src`.
- CORS: localhost siempre; otros dominios en `CORS_ORIGINS` (separados por comas).
- `POST /api/v1/ingest` exige la cabecera `X-API-Key` igual a `INGEST_API_KEY`; sin esa variable queda desactivado.
- En Render la conexión es por `DATABASE_URL`, que tiene prioridad sobre `DB_*`.
- Los tests usan `pg_aislado` con un esquema temporal que se revierte; no tocan los datos reales.

## Frontend

- `frontend/index.html`, `app.js` y `config.js` (`API_BASE_URL`: cambiarla por la URL de Render al desplegar).
- En local, desde la raíz: `python3 -m http.server 3000 -d frontend`.
