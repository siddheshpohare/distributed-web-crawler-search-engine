"""
crawl_benchmark.py — pages/sec with 1, 2, 4 ... workers, and the duplicate rate.

Each run crawls the WHOLE synthetic site (benchmarks/testsite.py) from a single seed
URL with N worker processes, then reports:

  pages/sec       successfully crawled pages / wall-clock seconds (workers released
                  together by a barrier; interpreter start-up is not counted)
  duplicate rate  (fetches - unique URLs fetched) / fetches, counted by the SERVER
                  for page URLs (robots.txt requests are reported separately)
  completeness    pages stored in PostgreSQL vs pages the site really has

Two modes:
  shared       N workers share ONE Redis frontier       (what this project built)
  independent  N workers, each with its own in-memory frontier and the same seed
               (the naive way to "parallelise"): baseline that shows why Redis is needed

Needs PostgreSQL (DATABASE_URL) and Redis (REDIS_URL).  Example:
    export DATABASE_URL=postgresql://postgres:PASSWORD@localhost:5432/crawlerdb
    export REDIS_URL=redis://:PASSWORD@localhost:6379/0
    python -m benchmarks.crawl_benchmark --workers 1 2 4 --reps 3
"""
import argparse
import json
import multiprocessing as mp
import os
import platform
import statistics
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path

RESULTS = Path(__file__).parent / "results"


# ----------------------------------------------------------------- child processes
def _worker_main(mode: str, namespace: str, seed_url: str, barrier, out_q, delay: float):
    os.environ["ALLOW_PRIVATE_HOSTS"] = "true"
    from api.db.session import SessionLocal            # imported here so spawn children pay the cost before the barrier
    from crawler.engine import crawl_one
    from crawler.robots import RobotsCache

    if mode == "shared":
        from crawler.redis_frontier import RedisFrontier
        from crawler.worker import run_worker
        RedisFrontier(namespace=namespace).ping()
        barrier.wait()
        n = run_worker(namespace, None, delay, name=f"w{os.getpid()}")
    else:                                               # independent: private in-memory frontier
        from crawler.frontier import Frontier
        frontier = Frontier()
        frontier.add(seed_url)
        db, robots, last, n = SessionLocal(), RobotsCache(), {}, 0
        barrier.wait()
        while (url := frontier.next()) is not None:
            try:
                n += bool(crawl_one(db, url, frontier, robots, last, delay))
            except Exception as exc:
                db.rollback()
                print(f"[independent] {exc!r}")
        db.close()
    out_q.put(n)


# ----------------------------------------------------------------- helpers
def _http(url: str, method="GET"):
    req = urllib.request.Request(url, method=method, data=b"" if method == "POST" else None)
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read() or b"{}")


def start_site(domains, pages, latency_ms, base_port):
    proc = subprocess.Popen([sys.executable, "-m", "benchmarks.testsite", "--domains", str(domains), "--pages", str(pages),
                             "--latency-ms", str(latency_ms), "--base-port", str(base_port)],
                            stdout=subprocess.PIPE, text=True)
    proc.stdout.readline()                                # "test site up ..."
    return proc


def reset_db():
    from sqlalchemy import text
    from api.db.migrate import ensure_columns
    from api.db.models import Base
    from api.db.session import engine
    Base.metadata.create_all(bind=engine)
    ensure_columns(engine)
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE pages RESTART IDENTITY"))


def count_success_pages() -> int:
    from sqlalchemy import text
    from api.db.session import engine
    with engine.connect() as conn:
        return conn.execute(text("SELECT count(*) FROM pages WHERE crawl_status='success'")).scalar_one()


def run_once(mode: str, workers: int, seed_url: str, control: str, expected_pages: int, delay: float) -> dict:
    ctx = mp.get_context("spawn")
    reset_db()
    _http(f"{control}/__reset", "POST")
    namespace = uuid.uuid4().hex[:12]
    if mode == "shared":
        from crawler.redis_frontier import RedisFrontier
        RedisFrontier(namespace=namespace).add(seed_url)

    barrier, out_q = ctx.Barrier(workers + 1), ctx.Queue()
    procs = [ctx.Process(target=_worker_main, args=(mode, namespace, seed_url, barrier, out_q, delay)) for _ in range(workers)]
    [p.start() for p in procs]
    barrier.wait()                                         # all workers imported, connected, ready
    t0 = time.perf_counter()
    [p.join() for p in procs]
    elapsed = time.perf_counter() - t0

    per_worker = sorted((out_q.get() for _ in procs), reverse=True)
    stats = _http(f"{control}/__stats")
    fetches = sum(stats["requests"].values())
    unique = len(stats["requests"])
    stored = count_success_pages()
    if mode == "shared":
        from crawler.redis_frontier import RedisFrontier
        RedisFrontier(namespace=namespace).close()
    return {
        "mode": mode, "workers": workers, "elapsed_s": round(elapsed, 2),
        "pages_stored": stored, "pages_expected": expected_pages,
        "pages_per_sec": round(stored / elapsed, 2),
        "fetches": fetches, "unique_urls_fetched": unique,
        "duplicate_fetches": fetches - unique,
        "duplicate_rate_pct": round(100 * (fetches - unique) / fetches, 2) if fetches else 0.0,
        "robots_requests": stats["robots"],
        "pages_per_worker": per_worker,
    }


def summarize(runs: list[dict]) -> dict:
    pps = [r["pages_per_sec"] for r in runs]
    return {
        "mode": runs[0]["mode"], "workers": runs[0]["workers"], "reps": len(runs),
        "pages_per_sec_median": round(statistics.median(pps), 2),
        "pages_per_sec_min": min(pps), "pages_per_sec_max": max(pps),
        "elapsed_s_median": round(statistics.median(r["elapsed_s"] for r in runs), 2),
        "duplicate_rate_pct_max": max(r["duplicate_rate_pct"] for r in runs),
        "duplicate_fetches_total": sum(r["duplicate_fetches"] for r in runs),
        "fetches_median": int(statistics.median(r["fetches"] for r in runs)),
        "complete": all(r["pages_stored"] == r["pages_expected"] for r in runs),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, nargs="*", default=[1, 2, 4])
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--domains", type=int, default=10)
    ap.add_argument("--pages", type=int, default=40, help="pages per domain")
    ap.add_argument("--latency-ms", type=float, default=100)
    ap.add_argument("--delay", type=float, default=0.0, help="per-domain politeness delay inside each worker")
    ap.add_argument("--base-port", type=int, default=9100)
    ap.add_argument("--baseline", nargs="*", type=int, default=[2, 4],
                    help="worker counts for the independent (no shared queue) baseline; empty to skip")
    ap.add_argument("--out", default="crawl_benchmark")
    ap.add_argument("--confirm-truncate", action="store_true",
                    help="REQUIRED: this benchmark empties the `pages` table before every run")
    args = ap.parse_args()
    if not args.confirm_truncate:
        sys.exit("This benchmark TRUNCATEs the `pages` table (all crawled data) before each run.\n"
                 "Use a throw-away database and re-run with --confirm-truncate.")

    site = start_site(args.domains, args.pages, args.latency_ms, args.base_port)
    control = f"http://127.0.0.1:{args.base_port}"
    seed = f"http://127.0.0.1:{args.base_port + 1}/p0.html"
    expected = args.domains * args.pages
    all_runs, summaries = [], []
    plan = [("shared", w, args.reps) for w in args.workers] + [("independent", w, 1) for w in (args.baseline or [])]
    try:
        for mode, w, reps in plan:
            runs = []
            for rep in range(reps):
                r = run_once(mode, w, seed, control, expected, args.delay)
                runs.append(r)
                print(f"[{mode:11}] workers={w} rep={rep + 1}/{reps}  {r['elapsed_s']:6.1f}s  "
                      f"{r['pages_per_sec']:6.2f} pages/s  stored={r['pages_stored']}/{expected}  "
                      f"fetches={r['fetches']}  dup={r['duplicate_rate_pct']}%", flush=True)
            all_runs += runs
            summaries.append(summarize(runs))
    finally:
        site.terminate()

    env = {"cpu_count": os.cpu_count(), "python": platform.python_version(), "platform": platform.platform(),
           "site": {"domains": args.domains, "pages_per_domain": args.pages, "latency_ms": args.latency_ms},
           "politeness_delay_s": args.delay}
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / f"{args.out}.json").write_text(json.dumps({"environment": env, "summary": summaries, "runs": all_runs}, indent=2))
    print(json.dumps(summaries, indent=2))


if __name__ == "__main__":
    main()
