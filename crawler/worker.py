"""
worker.py — a crawler worker process that shares one Redis frontier (Phase 4).

Start any number of these against the same namespace; they cooperate through the
atomic Redis frontier, so no URL is fetched twice.

    # terminal 1: put seeds in the shared queue
    python -m crawler.worker --namespace mycrawl --seed https://example.com
    # terminals 2..N (or the same command repeated): more workers on the same crawl
    python -m crawler.worker --namespace mycrawl

A worker exits when the crawl is finished (queue empty AND nothing in flight on
any worker) or when --max-pages pages have been crawled across all workers.

Known gaps (see PHASE_3_REDIS.md): the per-domain politeness delay is tracked per
process, popped URLs have no lease yet, and pages are not added to the API's
in-memory search index — call POST /api/v1/search/reindex afterwards.
"""

import argparse
import time

from api.db.session import SessionLocal
from crawler.engine import DEFAULT_DELAY, crawl_one
from crawler.redis_frontier import RedisFrontier
from crawler.robots import RobotsCache

IDLE_SLEEP = 0.02     # seconds to wait when the queue is empty but other workers are busy


def run_worker(namespace: str, max_pages: int | None = None, delay: float = DEFAULT_DELAY,
               name: str = "worker") -> int:
    frontier = RedisFrontier(namespace=namespace)
    db = SessionLocal()
    robots = RobotsCache()
    last_request: dict[str, float] = {}
    crawled = 0
    try:
        while True:
            if max_pages is not None and frontier.total_crawled() >= max_pages:
                break
            url = frontier.next()
            if url is None:
                if frontier.is_finished():
                    break
                time.sleep(IDLE_SLEEP)          # another worker may still add links
                continue
            try:
                if crawl_one(db, url, frontier, robots, last_request, delay):
                    crawled += 1
            except Exception as exc:
                db.rollback()
                print(f"[{name}] error on {url}: {exc!r}")
            finally:
                frontier.task_done()            # only after the links were added
    finally:
        db.close()
    return crawled


def main() -> None:
    ap = argparse.ArgumentParser(description="Crawler worker sharing a Redis frontier")
    ap.add_argument("--namespace", required=True, help="crawl id; all workers of one crawl share it")
    ap.add_argument("--seed", action="append", default=[], help="seed URL (repeatable)")
    ap.add_argument("--max-pages", type=int, default=None, help="stop after this many pages in total")
    ap.add_argument("--delay", type=float, default=DEFAULT_DELAY)
    args = ap.parse_args()

    if args.seed:
        frontier = RedisFrontier(namespace=args.namespace)
        for url in args.seed:
            frontier.add(url)
    n = run_worker(args.namespace, args.max_pages, args.delay)
    print(f"[worker] crawled {n} pages")


if __name__ == "__main__":
    main()
