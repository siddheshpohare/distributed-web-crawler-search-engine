# Distributed Web Crawler & Search Engine

A production-style backend and distributed-systems project that crawls web pages, discovers new URLs, indexes content, and serves a search API.

Built in phases — from a simple single-process crawler to a fully distributed, observable, cloud-deployed system.

---

## Tech Stack

| Layer | Technology |
|---|---|
| Language | Python |
| API Framework | FastAPI |
| Database | PostgreSQL |
| Cache / Queue | Redis |
| HTTP Client | httpx |
| HTML Parsing | BeautifulSoup |
| Search | Custom Inverted Index → OpenSearch |
| Ranking | TF-IDF → BM25 |
| Containerization | Docker + Docker Compose |
| CI/CD | GitHub Actions |
| Cloud | AWS |
| Monitoring | Prometheus + Grafana |
| Testing | pytest + Locust |

---

## Project Phases

| Phase | Focus | Status |
|---|---|---|
| 1 | Basic Crawler (seed → fetch → extract → queue) | ✅ Complete |
| 2 | REST API (FastAPI + PostgreSQL) | ✅ Complete |
| 3 | Redis Queue (async producer/consumer) | 🔜 |
| 4 | Distributed Crawling (multiple workers) | 🔜 |
| 5 | Reliability (retries, backoff, leases) | 🔜 |
| 6 | Search Engine (inverted index, BM25) | 🔜 |
| 7 | Performance (caching, indexes, pooling) | 🔜 |
| 8 | DevOps (Docker, CI/CD) | 🔜 |
| 9 | Observability (Prometheus, Grafana) | 🔜 |
| 10 | Cloud Deployment (AWS) | 🔜 |

---

## Phase 1 — Journey Summary

Phase 1 was built and refined through three distinct iterations. Each one
exposed a real systems-engineering problem.

### Iteration 1 — Plain FIFO Queue
Started with a single `deque`. All URLs from all domains sit in one queue
in insertion order. The crawler worked but heavily starved the second seed
domain (17 core-stack pages vs 1 india.gov.in page in 20 crawls).

Also discovered and fixed: `india.gov.in` blocking the default `httpx`
User-Agent with HTTP 403 — fixed by using a Chrome browser User-Agent.

### Iteration 2 — Domain-Priority Min-Heap
Replaced the plain deque with a `heapq` keyed by **per-domain crawl count**.
Each domain gets its own internal FIFO deque. The heap always serves the
domain with the fewest pages crawled — fair round-robin across all active
domains.

Result: 17 domains each got 1–2 crawls instead of one domain dominating.
Unique URLs discovered jumped from 296 → 876.

### Iteration 3 — Virtual-Time Floor (Dormant Flow Burst Fix)
Identified the **Dormant Flow Burst** problem — the same class of starvation
bug that forced the Linux kernel CFS scheduler to adopt virtual runtimes.

**The bug:** A domain that was dormant (had no URLs) while others advanced
re-enters the heap with its stale historical count (e.g. 0 while the active
domain is at 88). It gets 88 consecutive turns, starving the active domain
that did nothing wrong.

**The fix:** Added `_global_min_count` — a virtual-time floor that advances
by +1 on every URL served. When any domain is pushed onto the heap, its key
is clamped to `max(own_count, floor)`. A dormant domain that reactivates
lands at the current floor (one priority slot) rather than its stale low
count.

This is identical in principle to how Linux CFS clamps a waking task's
`vruntime` to `min_vruntime` before reinserting it into the scheduler's
red-black tree.

---

## Phase 2 — Journey Summary

Phase 2 wraps the Phase 1 crawler behind a REST API using **FastAPI** and
introduces the first **persistent storage** — PostgreSQL.

### What changed

| Before (Phase 1) | After (Phase 2) |
|---|---|
| `python main.py` (script) | `uvicorn api.main:app` (always-on server) |
| `print()` output | PostgreSQL rows via SQLAlchemy ORM |
| Hardcoded `SEED_URLS` | `POST /api/v1/crawl` (trigger via HTTP) |
| No query capability | `GET /api/v1/pages`, `GET /api/v1/pages/{id}` |
| No status visibility | `GET /api/v1/crawl/status` reads live stats from the `pages` table |
| Ad hoc crawl loop | Request-handled crawl launcher with background task execution |

### Key design decisions

| Decision | Why |
|---|---|
| Background task for `POST /api/v1/crawl` | Lets the HTTP request return immediately while the crawl continues in the background |
| SQLAlchemy ORM + `Page` model | Persistence and reads are handled through a typed database model rather than raw SQL strings |
| `Base.metadata.create_all()` on startup | Keeps local development simple while the app auto-creates tables if they do not exist |
| `from_attributes=True` on Pydantic schemas | Allows FastAPI to serialize ORM rows directly into API responses |
| Phase 1 crawler untouched | `fetcher`, `frontier`, `parser`, and the crawl loop remain reusable and independent from the API layer |
| Status computed from the database | `/crawl/status` reports actual persisted crawl results instead of an in-memory snapshot |

---

## Quick Start

### Docker Compose (recommended)

Docker runs the FastAPI application and PostgreSQL together. The PostgreSQL
password is intentionally kept in a local `.env` file, never in Git.

```powershell
# 1. Edit .env and set a long password containing only letters and digits.
#    .env is ignored by Git. .env.example is the safe template committed here.

# 2. Build and start the API plus PostgreSQL.
docker compose up --build
```

Open the search UI at **http://localhost:8000/ui** or the API documentation at
**http://localhost:8000/docs**.

Useful Docker commands:

```powershell
# Follow API logs
docker compose logs -f api

# Stop the containers while keeping PostgreSQL data
docker compose down

# Reset the local database only when its data is not needed
docker compose down -v
```

If an existing Docker volume was initialized with the previous password, either
reset it with `docker compose down -v`, or change the PostgreSQL user password
inside the running database to match `.env`. Do not commit `.env`.

### Phase 1 — Run the crawler directly

```bash
pip install -r requirements.txt

# from the repository root
python -m crawler.main
```

### Phase 2 — Run the REST API

```bash
# 1. Install all dependencies
pip install -r requirements.txt

# 2. Create the PostgreSQL database (PostgreSQL must be running)
psql -U postgres -c "CREATE DATABASE crawlerdb;"

# 3. Set the connection string
# Windows PowerShell:
$env:DATABASE_URL = "postgresql+psycopg2://postgres:YOUR_PASSWORD@localhost:5432/crawlerdb"
# macOS/Linux:
export DATABASE_URL="postgresql+psycopg2://postgres:YOUR_PASSWORD@localhost:5432/crawlerdb"

# 4. Start the server (tables are auto-created on startup)
uvicorn api.main:app --reload

# 5. Open Swagger UI
# http://127.0.0.1:8000/docs
```

#### Trigger a crawl via API

```bash
curl -X POST http://127.0.0.1:8000/api/v1/crawl \
  -H "Content-Type: application/json" \
  -d '{"seed_urls": ["https://example.com"], "max_pages": 10}'
```

Check live crawl stats:

```bash
curl http://127.0.0.1:8000/api/v1/crawl/status
```

#### Search the crawled pages

Crawled page text is stored in PostgreSQL and indexed in memory (TF-IDF).
The index is rebuilt from the database on startup and updated as pages arrive.

```bash
curl "http://127.0.0.1:8000/api/v1/search?q=distributed+systems"
```

Or open the UI at **http://127.0.0.1:8000/ui** — it has a search box and a
"Crawl new pages" panel.

#### Crawler safety defaults

- Seed URLs and every redirect must resolve to a **public** address (blocks
  `localhost`, private ranges and the cloud metadata IP). For local testing
  only: `export ALLOW_PRIVATE_HOSTS=true`.
- `robots.txt` is honoured, with at least 0.5 s between requests to one domain.
- Pages are capped at 2 MB and non-HTML responses are not downloaded.

#### Run the tests

```bash
pip install -r requirements-dev.txt
pytest
```

---

## Project Structure

```
.
├── api/                        ← Phase 2: REST API
│   ├── main.py                 ← FastAPI app, mounts all routers
│   ├── schemas.py              ← Pydantic request/response models
│   ├── db/
│   │   ├── session.py          ← SQLAlchemy engine + session factory
│   │   ├── models.py           ← ORM models (Page table)
│   │   └── migrate.py          ← adds columns missing from older databases
│   └── routes/
│       ├── health.py           ← GET /health
│       ├── crawl.py            ← POST /api/v1/crawl, GET /api/v1/crawl/status
│       └── pages.py            ← GET /api/v1/pages, GET /api/v1/pages/{id}
├── crawler/                    ← crawl loop and its building blocks
│   ├── main.py                 ← Phase 1 script (python -m crawler.main)
│   ├── engine.py               ← crawl loop used by the API (DB + search index)
│   ├── fetcher.py              ← safe HTTP GET: SSRF check, size cap, streaming
│   ├── parser.py               ← one-pass title / text / link extraction
│   ├── urls.py                 ← URL normalisation + binary-file filter
│   ├── robots.py               ← robots.txt cache
│   ├── security.py             ← public-address (SSRF) check
│   └── frontier.py             ← Virtual-time domain-priority URL frontier
├── search/                     ← search over crawled pages
│   ├── indexer.py              ← in-memory inverted index, TF-IDF ranking
│   ├── service.py              ← rebuild the index from the database
│   └── router.py               ← GET /api/v1/search, /stats, POST /reindex
├── static/index.html           ← search UI (served at /ui)
├── tests/                      ← pytest suite
├── requirements.txt            ← runtime dependencies
├── requirements-dev.txt        ← + pytest
├── setup_db.sql                ← Manual SQL for DB/table setup
├── PHASE_1_CRAWLER.md          ← Phase 1 journey, design notes & code walkthrough
├── PHASE_2_API.md              ← Phase 2 spec: endpoints, schema, build plan
└── distributed_web_crawler_search_engine_project.md  ← Full project spec
```

---

## API Endpoints (Phase 2)

| Method | Endpoint | What it does |
|---|---|---|
| `GET` | `/health` | Liveness check — returns `{"status": "ok"}` |
| `POST` | `/api/v1/crawl` | Start a crawl with seed URLs + page limit |
| `GET` | `/api/v1/crawl/status` | Return stats from the last crawl run |
| `GET` | `/api/v1/pages` | List all crawled pages (paginated) |
| `GET` | `/api/v1/pages/{id}` | Get a single page record by ID |
| `GET` | `/api/v1/search?q=...` | Ranked full-text search (`page`, `page_size`) |
| `GET` | `/api/v1/search/stats` | Documents and unique terms in the index |
| `POST` | `/api/v1/search/reindex` | Rebuild the index from the database |
| `GET` | `/ui` | Search UI |

Interactive docs: **http://127.0.0.1:8000/docs**

---

## Key Engineering Decisions

### Phase 1

| Decision | Why |
|---|---|
| `heapq` over `deque` | FIFO causes domain starvation when seeds have unequal link counts |
| Per-domain internal deques | BFS within a domain; heap decides cross-domain ordering |
| Virtual-time floor (`_global_min_count`) | Prevents Dormant Flow Burst — dormant domains cannot monopolise the scheduler when they reactivate |
| Push-time clamp + pop-time tick | Two-sided guard: heap entries are always ordered by virtual time, and the floor ticks forward on every crawl |
| Chrome User-Agent | Some servers block bot User-Agents with HTTP 403 |
| `follow_redirects=True` | Handles HTTP 301/302 transparently |
| Skip on fetch failure (no count increment) | Failed pages don't waste the domain's priority budget |

### Phase 2

| Decision | Why |
|---|---|
| Background crawl task | The API responds immediately while the crawler runs in the background |
| Unique URL persistence in `pages` | Prevents duplicate crawl rows for the same URL and gives a stable source for status + query APIs |
| `create_all()` on lifespan startup | Auto-creates the database tables for local/dev use without manual schema setup |
| DB-driven status aggregation | `/api/v1/crawl/status` computes totals and domains from actual stored records instead of an in-memory queue snapshot |
| Pydantic request validation | `HttpUrl` validation and bounds checks ensure malformed or empty crawl requests are rejected early |

---

## Project Story and Current Direction

The project started as a small Python crawler that fetched seed URLs, extracted
links, and queued newly discovered pages. A simple FIFO queue exposed a fairness
problem: link-rich domains starved other domains. The frontier was redesigned
around per-domain queues and a min-heap, then strengthened with a virtual-time
floor so dormant domains cannot return and monopolize crawl turns.

Phase 2 introduced FastAPI, PostgreSQL, typed request/response models, and
background crawl jobs. The current integration connects that stored crawl data
to a browser search UI and an in-memory TF-IDF index. Successful pages now save
their title and visible text in PostgreSQL, enter the search index immediately,
and rebuild the index from PostgreSQL whenever the API starts.

Recent reliability work adds URL canonicalization, `robots.txt` checks,
per-domain crawl delays, protection against private-network and metadata URLs,
safer redirect/non-HTML handling, and tests for the core crawler and index.

The next milestone is Redis: a shared frontier and deduplication layer, durable
worker jobs outside the API process, caching for frequent search queries, and
better retry/lease visibility for distributed crawling.

---

## Documentation

The README is the active project guide: setup, architecture, project story,
current behavior, and next milestone all live here. The older phase documents
remain as historical reference and are not part of the current change set.
