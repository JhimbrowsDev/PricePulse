# PricePulse

Motor de inteligencia de precios y catálogo.

## El problema de negocio

Quien vende online compite en un mercado donde los precios cambian constantemente y cada fuente describe el mismo producto a su manera. Esto provoca:

- **Márgenes perdidos**, por reaccionar tarde a cambios de precio o vender por debajo de lo necesario.
- **Catálogos inconsistentes**, con duplicados y nombres que no coinciden entre proveedores.
- **Búsquedas pobres**: la búsqueda por palabras exactas no relaciona "portátil ligero para estudiar" con "ultrabook de 13 pulgadas".

PricePulse busca consolidar catálogos y precios de distintas fuentes, normalizarlos y permitir encontrar y comparar productos. La búsqueda por significado queda como mejora futura.

## Arquitectura prevista

```mermaid
flowchart LR
    CSV[CSV de catálogo y precios] --> ETL[ETL con Polars]
    ETL --> DB[(PostgreSQL 17 + pgvector)]
    DB <--> API[API FastAPI]
    API <--> WEB[Web estática]

    subgraph Render
        API
        DB
    end
    subgraph Vercel
        WEB
    end
```

| Componente | Tecnología | Despliegue |
| --- | --- | --- |
| API y ETL (`backend/`) | Python, `uv`, FastAPI, Polars | Render |
| Base de datos | PostgreSQL 17 + `pgvector` | Render |
| Web y portafolio (`frontend/`) | HTML, Tailwind CSS (CDN), Vanilla JS | Vercel |

## Estructura

```
PricePulse/
├── backend/
│   ├── src/        # API y ETL
│   ├── tests/      # pytest
│   └── data/       # CSVs de prueba (no versionados)
├── frontend/       # Web estática
├── docs/           # Documentación
└── bruno/          # Pruebas HTTP
```

## Estado del proyecto

- [x] Fase 1: Cimientos, estructura del monorepo y Git
- [x] Fase 2: Base de datos e ingesta ETL con Polars
- [x] Fase 3: API FastAPI
- [x] Fase 4: Frontend estático
- [ ] Fase 5: Despliegue
- Mejora opcional futura: búsqueda semántica

## Puesta en marcha

Requisitos: [uv](https://docs.astral.sh/uv/).

```bash
cd backend
uv sync
cp .env.example .env
# completa DB_PASSWORD e INGEST_API_KEY, y crea la base indicada en DB_NAME
uv run python src/etl.py
```

El ETL aplica el esquema, limpia el CSV con Polars y registra cada ejecución. Repetirlo con el mismo archivo no duplica datos. Un precio inválido, o que varía más de un 25% respecto al último aceptado, queda marcado como anomalía y no cambia el precio actual.

### API

```bash
cd backend
uv run uvicorn main:app --app-dir src --reload --reload-dir src   # http://127.0.0.1:8000/docs
uv run pytest
```

Para probarla con Bruno, abre la carpeta `bruno/` como colección.

### Web

Con la API en marcha, desde la raíz del repositorio:

```bash
python3 -m http.server 3000 -d frontend   # http://localhost:3000
```

La URL de la API se cambia en `frontend/config.js`.
