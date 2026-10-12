"""
routes/crawl.py — Crawl Endpoints (Phase 2)

POST /api/v1/crawl          → Start a new crawl job
GET  /api/v1/crawl/status   → Get live crawl statistics from the DB
"""

from collections import Counter
from urllib.parse import urlparse

from fastapi import APIRouter, BackgroundTasks, Depends
from sqlalchemy.orm import Session

from api.db.models import Page
from api.db.session import get_db
from api.schemas import CrawlRequest, CrawlResponse, StatusResponse
from crawler.engine import run_crawl

router = APIRouter(prefix="/api/v1", tags=["Crawl"])


@router.post("/crawl", response_model=CrawlResponse)
def start_crawl(payload: CrawlRequest, background_tasks: BackgroundTasks):
    """Start a new crawl job in the background."""
    seeds = [str(url) for url in payload.seed_urls]
    background_tasks.add_task(run_crawl, seeds, payload.max_pages)
    return CrawlResponse(
        message="Crawl started",
        seed_count=len(seeds),
        max_pages=payload.max_pages,
        pages_crawled=0,
    )

@router.get("/crawl", response_model=CrawlResponse)
def get_crawl_status(db: Session = Depends(get_db)):
    """Return live crawl statistics from the database."""
    pages_crawled = db.query(Page).filter(Page.crawl_status == "success").count()
    pages_failed = db.query(Page).filter(Page.crawl_status == "failed").count()
    unique_urls_seen = db.query(Page).count()

    rows = db.query(Page.url).all()
    domain_breakdown = Counter(
        urlparse(url).netloc for (url,) in rows if url and urlparse(url).netloc
    )

    return CrawlResponse(
        message="Crawl status",
        seed_count=0,
        max_pages=None,
        pages_crawled=pages_crawled,
        pages_failed=pages_failed,
        unique_urls_seen=unique_urls_seen,
        domain_breakdown=dict(domain_breakdown.most_common()),
    )


@router.get("/crawl/status", response_model=StatusResponse)
def get_crawl_status(db: Session = Depends(get_db)):
    """Return live crawl statistics from the database."""
    pages_crawled = db.query(Page).filter(Page.crawl_status == "success").count()
    pages_failed = db.query(Page).filter(Page.crawl_status == "failed").count()
    unique_urls_seen = db.query(Page).count()

    rows = db.query(Page.url).all()
    domain_breakdown = Counter(
        urlparse(url).netloc for (url,) in rows if url and urlparse(url).netloc
    )

    return StatusResponse(
        pages_crawled=pages_crawled,
        pages_failed=pages_failed,
        queue_size=0,
        unique_urls_seen=unique_urls_seen,
        domain_breakdown=dict(domain_breakdown.most_common()),
    )