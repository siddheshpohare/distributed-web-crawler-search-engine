"""
search_eval.py — retrieval quality of THIS search engine on the Cranfield test collection.

Cranfield: 1,400 aerodynamics abstracts, 225 natural-language queries, and human
relevance judgments (code 1 = complete answer ... 4 = minimal interest).

End to end, through the project's own pipeline:
  1. serve the 1,400 abstracts as web pages on localhost
  2. crawl them with N worker processes sharing the Redis frontier -> PostgreSQL
  3. build the search index from the database (same code path as API start-up)
  4. run all 225 queries and score the rankings against the judgments

Metrics (higher is better):  P@10, nDCG@10 (graded gain = 5 - code), MAP.
Only judgments with code 1-4 count as relevant. Code -1 (one document per query,
apparently the paper the question was written from) is NOT counted; a sensitivity
run that counts it is reported too.

Data (not bundled; free for research): cran.all.1400, cran.qry, cranqrel from the
University of Glasgow  http://ir.dcs.gla.ac.uk/resources/test_collections/cran/
Put them in benchmarks/data/cran/ (or pass --data).

    export DATABASE_URL=postgresql://postgres:PASSWORD@localhost:5432/crawlerdb
    export REDIS_URL=redis://:PASSWORD@localhost:6379/0
    python -m benchmarks.search_eval --workers 4
"""
import argparse
import functools
import html
import json
import math
import os
import random
import re
import statistics
import subprocess
import sys
import threading
import time
import uuid
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = Path(__file__).parent / "results"
K = 10


# ------------------------------------------------------------------ Cranfield parsing
def parse_cran(path: Path) -> list[dict]:
    items, cur, tag = [], None, None
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.match(r"^\.(I|T|A|B|W)\b\s*(.*)$", line)
        if m:
            tag = m.group(1)
            if tag == "I":
                cur = {"I": m.group(2).strip(), "T": "", "W": ""}
                items.append(cur)
            continue
        if cur is not None and tag in ("T", "W"):
            cur[tag] += line + " "
    for it in items:
        it["T"], it["W"] = " ".join(it["T"].split()), " ".join(it["W"].split())
    return items


def load_qrels(path: Path) -> dict[int, dict[int, int]]:
    qrels: dict[int, dict[int, int]] = defaultdict(dict)
    for line in path.read_text().splitlines():
        p = line.split()
        if len(p) >= 3:
            qrels[int(p[0])][int(p[1])] = int(p[2])
    return qrels


# ------------------------------------------------------------------ metrics
def gain(code: int) -> int:
    return 5 - code if 1 <= code <= 4 else 0


def p_at_k(ranked: list[int], rel: dict[int, int], k=K) -> float:
    return sum(1 for d in ranked[:k] if gain(rel.get(d, 0)) > 0) / k


def ndcg_at_k(ranked: list[int], rel: dict[int, int], k=K) -> float:
    dcg = sum(gain(rel.get(d, 0)) / math.log2(i + 2) for i, d in enumerate(ranked[:k]))
    ideal = sorted((gain(c) for c in rel.values()), reverse=True)[:k]
    idcg = sum(g / math.log2(i + 2) for i, g in enumerate(ideal))
    return dcg / idcg if idcg else 0.0


def average_precision(ranked: list[int], rel: dict[int, int]) -> float:
    relevant = {d for d, c in rel.items() if gain(c) > 0}
    hits, total = 0, 0.0
    for i, d in enumerate(ranked, 1):
        if d in relevant:
            hits += 1
            total += hits / i
    return total / len(relevant) if relevant else 0.0


def bootstrap_ci(diffs: list[float], n=10_000, seed=1) -> tuple[float, float]:
    rng = random.Random(seed)
    means = sorted(statistics.fmean(rng.choices(diffs, k=len(diffs))) for _ in range(n))
    return means[int(0.025 * n)], means[int(0.975 * n)]


# ------------------------------------------------------------------ the web site
def make_site(docs: list[dict], port: int):
    pages = {"/index.html": "<html><head><title>-</title></head><body>"
             + "".join(f'<a href="/doc/{int(d["I"])}.html">&#8594;</a> ' for d in docs) + "</body></html>"}
    for d in docs:
        pages[f"/doc/{int(d['I'])}.html"] = (
            f"<html><head><title>{html.escape(d['T'])}</title></head>"
            f"<body><h1>{html.escape(d['T'])}</h1><p>{html.escape(d['W'])}</p></body></html>")

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        def log_message(self, *a): pass
        def do_GET(self):
            body = pages.get(self.path)
            code = 200 if body is not None else 404
            data = (body or "not found").encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8" if code == 200 else "text/plain")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    class S(ThreadingHTTPServer):
        daemon_threads = True
        request_queue_size = 256
        def handle_error(self, request, client_address): pass

    srv = S(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def crawl_collection(docs, workers: int, port: int) -> dict:
    os.environ["ALLOW_PRIVATE_HOSTS"] = "true"
    from benchmarks.crawl_benchmark import count_success_pages, reset_db
    from crawler.redis_frontier import RedisFrontier

    make_site(docs, port)
    reset_db()
    ns = uuid.uuid4().hex[:12]
    RedisFrontier(namespace=ns).add(f"http://127.0.0.1:{port}/index.html")      # seed BEFORE the workers start
    t0 = time.perf_counter()
    procs = [subprocess.Popen([sys.executable, "-m", "crawler.worker", "--namespace", ns, "--delay", "0"],
                              cwd=ROOT, env=os.environ.copy(), stdout=subprocess.DEVNULL) for _ in range(workers)]
    [p.wait() for p in procs]
    elapsed = time.perf_counter() - t0
    RedisFrontier(namespace=ns).close()
    return {"workers": workers, "pages_crawled": count_success_pages(), "expected_pages": len(docs) + 1,
            "crawl_seconds": round(elapsed, 1)}


# ------------------------------------------------------------------ evaluation
def load_pages():
    from api.db.models import Page
    from api.db.session import SessionLocal
    rows = []
    with SessionLocal() as db:
        for pid, url, title, content in db.query(Page.id, Page.url, Page.title, Page.content).filter(
                Page.crawl_status == "success", Page.content.isnot(None)):
            m = re.search(r"/doc/(\d+)\.html$", url)
            rows.append((pid, url, title or "", content, int(m.group(1)) if m else None))
    return rows


def build_index(rows, **config):
    from search.indexer import SearchIndex
    idx = SearchIndex(**config)
    for pid, url, title, content, _ in rows:
        idx.add(pid, url, title, content)
    return idx


def evaluate(idx, queries, qrels, page_to_doc, include_source=False) -> dict[str, list[float]]:
    out = {"p10": [], "ndcg10": [], "ap": [], "empty": 0}
    for qi, q in enumerate(queries, 1):
        _, res = idx.search(q["W"], limit=1400, snippets=False)
        ranked = [page_to_doc[r["id"]] for r in res if page_to_doc.get(r["id"])]
        rel = dict(qrels[qi])
        if include_source:                                     # sensitivity: count code -1 as "useful" (code 3)
            rel = {d: (3 if c == -1 else c) for d, c in rel.items()}
        out["p10"].append(p_at_k(ranked, rel))
        out["ndcg10"].append(ndcg_at_k(ranked, rel))
        out["ap"].append(average_precision(ranked, rel))
        out["empty"] += (not ranked)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(Path(__file__).parent / "data" / "cran"))
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--port", type=int, default=9300)
    ap.add_argument("--skip-crawl", action="store_true", help="reuse the pages already in PostgreSQL")
    ap.add_argument("--confirm-truncate", action="store_true",
                    help="REQUIRED unless --skip-crawl: the crawl step empties the `pages` table first")
    args = ap.parse_args()
    if not args.skip_crawl and not args.confirm_truncate:
        sys.exit("The crawl step TRUNCATEs the `pages` table (all crawled data). Use a throw-away database\n"
                 "and add --confirm-truncate, or add --skip-crawl to evaluate the pages already stored.")

    data = Path(args.data)
    for f in ("cran.all.1400", "cran.qry", "cranqrel"):
        if not (data / f).exists():
            sys.exit(f"missing {data / f}\nGet the Cranfield collection from "
                     f"http://ir.dcs.gla.ac.uk/resources/test_collections/cran/ and put the 3 files in {data}")
    docs, queries, qrels = parse_cran(data / "cran.all.1400"), parse_cran(data / "cran.qry"), load_qrels(data / "cranqrel")
    assert len(docs) == 1400 and len(queries) == 225 and len(qrels) == 225, "unexpected collection size"
    print(f"collection: {len(docs)} docs, {len(queries)} queries, {sum(map(len, qrels.values()))} judgments")

    crawl = {"skipped": True} if args.skip_crawl else crawl_collection(docs, args.workers, args.port)
    print("crawl:", crawl)

    rows = load_pages()
    page_to_doc = {pid: doc for pid, _, _, _, doc in rows}
    indexed_docs = sum(1 for r in rows if r[4])
    print(f"pages in PostgreSQL usable for search: {len(rows)} ({indexed_docs} are Cranfield documents)")

    from nltk.stem import PorterStemmer
    porter = functools.lru_cache(maxsize=None)(PorterStemmer().stem)
    variants = {
        "current engine (TF-IDF, no stemming)": dict(scoring="tfidf"),
        "TF-IDF + Porter stemming": dict(scoring="tfidf", stemmer=porter),
        "BM25": dict(scoring="bm25"),
        "BM25 + Porter stemming": dict(scoring="bm25", stemmer=porter),
    }
    results, per_query = {}, {}
    for name, cfg in variants.items():
        idx = build_index(rows, **cfg)
        r = evaluate(idx, queries, qrels, page_to_doc)
        s = evaluate(idx, queries, qrels, page_to_doc, include_source=True)
        per_query[name] = r
        results[name] = {"P@10": round(statistics.fmean(r["p10"]), 4), "nDCG@10": round(statistics.fmean(r["ndcg10"]), 4),
                         "MAP": round(statistics.fmean(r["ap"]), 4), "queries_with_no_results": r["empty"],
                         "nDCG@10_if_source_doc_counted": round(statistics.fmean(s["ndcg10"]), 4)}
        print(f"{name:40} P@10={results[name]['P@10']:.3f}  nDCG@10={results[name]['nDCG@10']:.3f}  MAP={results[name]['MAP']:.3f}")

    base = "current engine (TF-IDF, no stemming)"
    paired = {}
    for name in variants:
        if name == base:
            continue
        diffs = [a - b for a, b in zip(per_query[name]["ndcg10"], per_query[base]["ndcg10"])]
        lo, hi = bootstrap_ci(diffs)
        paired[name] = {"mean_diff_nDCG@10": round(statistics.fmean(diffs), 4), "ci95": [round(lo, 4), round(hi, 4)],
                        "queries_improved": sum(d > 1e-9 for d in diffs), "queries_worse": sum(d < -1e-9 for d in diffs),
                        "queries_tied": sum(abs(d) <= 1e-9 for d in diffs)}

    # a handful of concrete queries, as the person reading this would want to see them
    best = max(results, key=lambda n: results[n]["nDCG@10"])
    examples = []
    for qi in (1, 2, 3, 4, 5):
        examples.append({"query_no": qi, "text": queries[qi - 1]["W"][:90], "relevant_docs": sum(1 for c in qrels[qi].values() if gain(c) > 0),
                         base: {"P@10": round(per_query[base]["p10"][qi - 1], 2), "nDCG@10": round(per_query[base]["ndcg10"][qi - 1], 2)},
                         best: {"P@10": round(per_query[best]["p10"][qi - 1], 2), "nDCG@10": round(per_query[best]["ndcg10"][qi - 1], 2)}})

    RESULTS.mkdir(exist_ok=True)
    out = {"crawl": crawl, "collection": {"docs": 1400, "queries": 225, "judged_pairs": sum(map(len, qrels.values()))},
           "results": results, "paired_vs_current": paired, "best_variant": best, "example_queries": examples}
    (RESULTS / "search_eval.json").write_text(json.dumps(out, indent=2))
    print(json.dumps({"paired_vs_current": paired, "best": best, "examples": examples}, indent=2))


if __name__ == "__main__":
    main()
