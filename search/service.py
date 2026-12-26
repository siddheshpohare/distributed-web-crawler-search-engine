"""Rebuild the in-memory index from the database."""
from sqlalchemy.orm import Session

from api.db.models import Page
from search.indexer import index


def rebuild_from_db(db: Session) -> int:
    """Index every successfully crawled page that has stored text. Returns the count."""
    fresh = index.new_like()        # keep the live index's scoring / stemming settings
    rows = (
        db.query(Page.id, Page.url, Page.title, Page.content)
        .filter(Page.crawl_status == "success", Page.content.isnot(None))
        .yield_per(500)
    )
    for page_id, url, title, content in rows:
        fresh.add(page_id, url, title or "", content)
    index.replace_with(fresh)
    return fresh.stats()["documents"]
