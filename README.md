# NLP-to-SQL System

Explainable NLP-to-SQL system that converts natural language queries into executable SQL using schema-aware retrieval, validation, repair loops, and execution telemetry.

The system is designed for local, inspectable runs: Ollama provides generation + embeddings, FAISS powers semantic schema retrieval, and FastAPI + React expose the full query pipeline through an explainable interface.

![Frontend Demo](screenshots/nlp_to_sql_system.png)

## Features

- Natural language to SQL pipeline
- Local LLM via Ollama (generation + embeddings)
- FAISS schema retrieval (RAG)
- SQL validation layer (schema-aware)
- Repair/retry loop for validation and execution failures (bounded)
- Redis caching for repeat queries
- SQLite execution via SQLAlchemy
- React frontend
- FastAPI backend

## Architecture

Flow:

Query
→ Retrieval
→ SQL Generation
→ Validation
→ Repair
→ Execution
→ Cache

Component notes:

- Retrieval builds a schema subset (tables/columns + relationships) to reduce prompt scope.
- Validation checks that generated SQL is a single read-only `SELECT` and that identifiers match the schema subset.
- Repair uses the original question plus the failed SQL plus an error message (validator or SQLite/SQLAlchemy error) to request a corrected query.
- Cache stores successful results keyed by the user query plus a signature of the schema subset.

## Why Retrieval-Augmented Schema Context?

Instead of sending the entire database schema to the LLM, the system retrieves only the most relevant tables, relationships, and metadata for a query.

This improves:
- prompt efficiency
- scalability
- SQL accuracy
- hallucination reduction

The retrieval layer uses semantic schema search with FAISS-based similarity matching and relationship expansion.

## Tech Stack

### Backend
- FastAPI
- Pydantic
- SQLAlchemy

### Database & Cache
- SQLite
- Redis

### AI / Retrieval
- Ollama
- FAISS
- NumPy
- Schema-aware RAG

### Frontend
- React
- Vite
- CSS

## Repository layout

- `app/` — backend modules (API, services, retrieval, validation, DB)
- `frontend/` — React UI
- `tests/` — evaluation harness and query set
- `setup_db.py` — creates/seeds `test.db`

## API

The backend exposes a small API under `/api/v1`:

- `GET /api/v1/health` → `{ "status": "ok" }`
- `GET /api/v1/schema` → `{ "schema": { ... } }`
- `POST /api/v1/query` → runs the pipeline

Example request:

```bash
curl -X POST http://localhost:8000/api/v1/query \
	-H "Content-Type: application/json" \
	-d '{"query":"top restaurants by total revenue"}'
```

Example response shape (fields may be empty on failure):

```json
{
	"sql": "SELECT ...",
	"rows": [{"col": "value"}],
	"retrieved_tables": ["orders", "payments"],
	"latency_ms": 1234,
	"repair_attempts": 1,
	"success": true,
	"error": null
}
```

## Frontend

The React UI surfaces the key pipeline artifacts:

- generated SQL
- retrieved tables
- execution results (as a table)
- telemetry (latency)
- repair attempts

## Setup

### Prerequisites

- Python 3.10+
- Node.js 18+
- Ollama running locally on `http://localhost:11434`
- Redis reachable at `localhost:6379` (optional; enables caching)

### 1) Create and seed the SQLite database

This project uses a local SQLite file `test.db`.

```bash
python setup_db.py
```

### 2) Start Ollama and pull models

The backend defaults to:

- generation model: `qwen2.5:3b`
- embedding model: `nomic-embed-text`

```bash
ollama serve
ollama pull qwen2.5:3b
ollama pull nomic-embed-text
```

### 3) Install Python dependencies

```bash
pip install -r requirements.txt
```

### 4) Build the FAISS index (recommended)

This creates `app/data/indexes/index.faiss` and `app/data/indexes/metadata.json`.

```bash
python -m app.rag.indexer
```

### 5) Start Redis

Redis is optional. If it’s not running, the backend will continue without caching.

Example using Docker:

```bash
docker run --rm -p 6379:6379 redis:7-alpine
```

### 6) Run the backend

```bash
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

### 7) Run the frontend

```bash
cd frontend
npm install
npm run dev
```

The frontend reads an API base URL from `frontend/.env`:

```bash
VITE_API_BASE=http://localhost:8000
```

## Sample queries

- "show all users"
- "restaurants that are currently closed"
- "top restaurants by total revenue"
- "orders in the last 7 days"
- "successful payments by restaurant"
- "average order value by city"

## Evaluation

The evaluation harness runs the retriever/context builder in-process and runs `QueryService` in a subprocess with a per-query timeout.

```bash
python tests\evaluate_system.py
```

### Current Evaluation Metrics

- Retrieval recall: 1.0
- End-to-end SQL execution success: 40%
- Repair-trigger frequency: 60%

Interpretation:

- “SQL success rate” is the fraction of queries that produced executable SQL and returned results.
- “repair frequency” indicates how often at least one repair attempt was made.

## Screenshots 

![Frontend Demo](screenshots/frontend_ui.png)

## Current limitations

- SQLite-only execution (no Postgres/MySQL adapters)
- Local-only assumptions (Ollama and Redis default to localhost)
- No authentication/authorization; not multi-tenant
- Validation is conservative but not a full SQL sandbox (always treat execution as untrusted input)
- Retrieval quality depends on the built index and embedding model

## Security note

Avoid committing secrets (API keys, tokens) to the repository. Use `.env` files locally and ensure they are excluded via `.gitignore`.
