import time

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from api.db.session import get_db
from search.indexer import index
from search.service import rebuild_from_db

router = APIRouter(prefix="/api/v1/search", tags=["Search"])


class SearchResult(BaseModel):
    id: int
    url: str
    title: str
    snippet: str
    score: float


class SearchResponse(BaseModel):
    query: str
    total: int
    page: int
    page_size: int
    took_ms: float
    results: list[SearchResult]


@router.get("", response_model=SearchResponse)
def search(
    q: str = Query(..., min_length=1, max_length=200, description="Search query"),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=50),
):
    """Ranked full-text search over crawled pages."""
    started = time.perf_counter()
    total, results = index.search(q, limit=page_size, offset=(page - 1) * page_size)
    return SearchResponse(
        query=q,
        total=total,
        page=page,
        page_size=page_size,
        took_ms=round((time.perf_counter() - started) * 1000, 2),
        results=results,
    )


@router.get("/stats")
def search_stats():
    """How many pages and unique terms are in the index."""
    return index.stats()


@router.post("/reindex")
def reindex(db: Session = Depends(get_db)):
    """Rebuild the index from the database (e.g. after editing rows by hand)."""
    return {"reindexed": rebuild_from_db(db)}
