import time

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from .indexer import index

router = APIRouter(tags=["search"])


class DocumentIn(BaseModel):
    url: str = Field(..., min_length=1)
    title: str = ""
    content: str = Field(..., min_length=1)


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


@router.get("/search", response_model=SearchResponse)
def search(
    q: str = Query(..., min_length=1, max_length=200, description="Search query"),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=50),
):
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


@router.post("/documents", status_code=201)
def add_document(doc: DocumentIn):
    """Manually index a page (useful for testing before wiring the crawler in)."""
    doc_id = index.add(doc.url, doc.title, doc.content)
    return {"id": doc_id, **index.stats()}


@router.get("/documents/{doc_id}")
def get_document(doc_id: int):
    doc = index.get(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    return doc


@router.delete("/documents/{doc_id}", status_code=204)
def delete_document(doc_id: int):
    if not index.remove(doc_id):
        raise HTTPException(status_code=404, detail="Document not found")


@router.get("/stats")
def stats():
    return index.stats()


@router.post("/index/save")
def save_index():
    index.save()
    return {"saved": True, **index.stats()}