# Utah Zoning Intelligence Lake

Statewide Utah zoning ingestion scaffold focused on raw evidence retention, canonical metadata, and traceable extraction.

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .[dev]
cp .env.example .env
zoning db init
zoning crawl discover-jurisdictions
zoning crawl jurisdiction --slug lehi
zoning parse jurisdiction --slug lehi
zoning extract jurisdiction --slug lehi
zoning app serve --host 127.0.0.1 --port 8787
```

## Current scope

- Postgres-centered metadata model
- Local or Azure Blob-backed artifact storage
- Seeded Utah jurisdiction registry
- HTML, PDF, and ArcGIS metadata crawl/parsing scaffolding
- Citation-oriented extraction scaffolding
- CSV/JSON exports and coverage audits
- Local zoning query web app with provenance-first evidence cards

## Local query app

Run:

```bash
zoning app serve --host 127.0.0.1 --port 8787
```

Then open `http://127.0.0.1:8787`.

Features:
- jurisdiction filter
- direct evidence retrieval from stored documents, sections, and citations
- provenance cards with source URLs
- optional OpenAI-compatible synthesis if `ZONING_LLM_API_KEY` is set
