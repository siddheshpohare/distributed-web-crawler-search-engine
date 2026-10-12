import time
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from api.db.models import Page
from api.db.session import SessionLocal
from crawler.fetcher import fetch_page
from crawler.frontier import Frontier
from crawler.parser import extract_links, extract_title

DEFAULT_DELAY = 0.5        # politeness delay between requests
ATTEMPT_MULTIPLIER = 5     # cap on attempts so dead links can't loop forever


def _save_page(db: Session, url, crawl_status, http_status, title=None) -> None:
    """Insert or update the single row for `url` (the column is UNIQUE)."""
    page = db.query(Page).filter(Page.url == url).first()
    if page is None:
        page = Page(url=url)
        db.add(page)
    page.crawl_status = crawl_status
    page.http_status = http_status
    page.title = title
    page.crawled_at = datetime.now(timezone.utc)
    db.commit()


def run_crawl(seed_urls: list[str], max_pages: int, delay: float = DEFAULT_DELAY) -> int:
    db = SessionLocal()          # own session: the request's one is closed after the response
    frontier = Frontier()
    crawled = attempts = 0
    max_attempts = max_pages * ATTEMPT_MULTIPLIER

    try:
        for url in seed_urls:
            frontier.add(url)

        while crawled < max_pages and attempts < max_attempts:
            url = frontier.next()
            if url is None:
                break
            attempts += 1

            status, html = fetch_page(url)
            if html is None:
                ok_but_not_html = status is not None and status < 400
                _save_page(db, url, "skipped" if ok_but_not_html else "failed", status)
                continue

            crawled += 1
            frontier.mark_crawled(url)
            _save_page(db, url, "success", status, extract_title(html))

            for link in extract_links(html, base_url=url):
                frontier.add(link)

            time.sleep(delay)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    return crawled