"""
engine.py — the crawl logic used by the API (Phase 2) and by crawler workers (Phase 4).

For every URL: robots.txt check -> polite fetch -> parse once -> save to the
database -> add to the in-memory search index -> enqueue new links.
"""

import time
from datetime import datetime, timezone
from urllib.parse import urlparse

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from api.db.models import Page
from api.db.session import SessionLocal
from crawler.fetcher import fetch_page
from crawler.frontier_factory import make_frontier
from crawler.parser import parse_page
from crawler.robots import RobotsCache
from search.indexer import index

DEFAULT_DELAY = 0.5        # minimum seconds between requests to the same domain
ATTEMPT_MULTIPLIER = 5     # cap on attempts so dead links can't loop forever


def _save_page(db: Session, url, crawl_status, http_status, title=None, content=None) -> int:
    """Insert or update the single row for `url`; returns its id.

    Title/content are only overwritten by a successful crawl, so a failed
    re-crawl keeps the last good copy. If another crawl inserts the same URL
    between our SELECT and INSERT, the UNIQUE constraint fires: we roll back and
    retry once as an update instead of crashing the whole crawl.
    """
    for attempt in (1, 2):
        page = db.query(Page).filter(Page.url == url).first()
        if page is None:
            page = Page(url=url)
            db.add(page)
        page.crawl_status = crawl_status
        page.http_status = http_status
        page.crawled_at = datetime.now(timezone.utc)
        if crawl_status == "success":
            page.title = title
            page.content = content
        try:
            db.commit()
            return page.id
        except IntegrityError:
            db.rollback()
            if attempt == 2:
                raise


def crawl_one(db: Session, url: str, frontier, robots: RobotsCache,
              last_request: dict[str, float], delay: float, on_page=None) -> bool:
    """Process one URL end to end. Returns True if a page was crawled successfully.

    robots.txt check -> per-domain politeness -> fetch -> parse once -> save ->
    optional `on_page(page_id, url, parsed)` hook -> mark crawled -> enqueue links.
    Shared by run_crawl() (API, one process) and crawler.worker (many processes).
    """
    if not robots.allowed(url):
        _save_page(db, url, "skipped", None)              # disallowed by robots.txt
        return False

    # Per-domain politeness: at least `delay` (or the site's Crawl-delay) apart.
    domain = urlparse(url).netloc
    wait = max(delay, robots.crawl_delay(url)) - (time.monotonic() - last_request.get(domain, -1e9))
    if wait > 0:
        time.sleep(wait)
    last_request[domain] = time.monotonic()

    status, html = fetch_page(url)
    if html is None:
        ok_but_not_html = status is not None and status < 400
        _save_page(db, url, "skipped" if ok_but_not_html else "failed", status)
        return False

    parsed = parse_page(html, base_url=url)
    page_id = _save_page(db, url, "success", status, parsed.title, parsed.text)
    if on_page:
        on_page(page_id, url, parsed)

    frontier.mark_crawled(url)
    for link in parsed.links:
        frontier.add(link)
    return True


def run_crawl(seed_urls: list[str], max_pages: int, delay: float = DEFAULT_DELAY) -> int:
    db = SessionLocal()          # own session: the request's one is closed after the response
    frontier = make_frontier()       # in-memory or Redis, chosen by FRONTIER_BACKEND
    robots = RobotsCache()
    last_request: dict[str, float] = {}      # domain -> monotonic time of last fetch
    crawled = attempts = 0
    max_attempts = max_pages * ATTEMPT_MULTIPLIER

    def to_index(page_id, url, parsed):
        index.add(page_id, url, parsed.title or "", parsed.text)

    try:
        for url in seed_urls:
            frontier.add(url)

        while crawled < max_pages and attempts < max_attempts:
            url = frontier.next()
            if url is None:
                break
            attempts += 1
            try:
                if crawl_one(db, url, frontier, robots, last_request, delay, on_page=to_index):
                    crawled += 1
            except Exception as exc:       # one bad page must not kill the whole crawl
                db.rollback()
                print(f"[ENGINE] Error on {url}: {exc!r}")
            finally:
                frontier.task_done()
    finally:
        frontier.close()             # Redis: delete this crawl's keys
        db.close()

    return crawled
