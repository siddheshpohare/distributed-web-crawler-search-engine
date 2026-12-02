"""Basic inverted index with TF-IDF ranking.

Kept storage-agnostic on purpose: later you can swap the in-memory dicts for
Redis (cache) or Postgres/Supabase (documents) without touching the API layer.
"""
import json
import math
import os
import re
import threading
from collections import Counter
from pathlib import Path

TOKEN_RE = re.compile(r"[a-z0-9]+")
STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "if", "in",
    "into", "is", "it", "no", "not", "of", "on", "or", "such", "that", "the",
    "their", "then", "there", "these", "they", "this", "to", "was", "will", "with",
}
TITLE_BOOST = 3  # a word in the title counts as 3 occurrences


def tokenize(text: str) -> list[str]:
    return [t for t in TOKEN_RE.findall(text.lower()) if len(t) > 1 and t not in STOPWORDS]


def extract_text(html: str) -> tuple[str, str]:
    """Return (title, visible_text) from raw HTML. Call this from the crawler."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    title = soup.title.get_text(strip=True) if soup.title else ""
    text = " ".join(soup.get_text(separator=" ").split())
    return title, text


class SearchIndex:
    def __init__(self, path: str | None = None):
        self.path = Path(path) if path else None
        self._lock = threading.RLock()
        self._docs: dict[int, dict] = {}            # id -> {url, title, content, length}
        self._postings: dict[str, dict[int, int]] = {}  # term -> {doc_id: tf}
        self._url_to_id: dict[str, int] = {}
        self._next_id = 1

    # ---------- writes ----------
    def add(self, url: str, title: str, content: str) -> int:
        """Index a page. Re-indexes in place if the URL was already added."""
        with self._lock:
            if url in self._url_to_id:
                doc_id = self._url_to_id[url]
                self._remove_postings(doc_id)
            else:
                doc_id = self._next_id
                self._next_id += 1
                self._url_to_id[url] = doc_id

            counts = Counter(tokenize(content))
            for term in tokenize(title):
                counts[term] += TITLE_BOOST
            for term, tf in counts.items():
                self._postings.setdefault(term, {})[doc_id] = tf

            self._docs[doc_id] = {
                "url": url,
                "title": title or url,
                "content": content,
                "length": max(sum(counts.values()), 1),
            }
            return doc_id

    def remove(self, doc_id: int) -> bool:
        with self._lock:
            doc = self._docs.pop(doc_id, None)
            if not doc:
                return False
            self._remove_postings(doc_id)
            self._url_to_id.pop(doc["url"], None)
            return True

    def _remove_postings(self, doc_id: int) -> None:
        for term in list(self._postings):
            self._postings[term].pop(doc_id, None)
            if not self._postings[term]:
                del self._postings[term]

    # ---------- reads ----------
    def get(self, doc_id: int) -> dict | None:
        with self._lock:
            doc = self._docs.get(doc_id)
            return {"id": doc_id, **doc} if doc else None

    def search(self, query: str, limit: int = 10, offset: int = 0) -> tuple[int, list[dict]]:
        terms = list(dict.fromkeys(tokenize(query)))  # unique, order kept
        if not terms:
            return 0, []

        with self._lock:
            n_docs = len(self._docs)
            scores: dict[int, float] = {}
            for term in terms:
                postings = self._postings.get(term)
                if not postings:
                    continue
                idf = math.log(1 + n_docs / len(postings))
                for doc_id, tf in postings.items():
                    scores[doc_id] = scores.get(doc_id, 0.0) + (1 + math.log(tf)) * idf

            ranked = sorted(
                ((s / math.sqrt(self._docs[d]["length"]), d) for d, s in scores.items()),
                reverse=True,
            )
            total = len(ranked)
            results = []
            for score, doc_id in ranked[offset: offset + limit]:
                doc = self._docs[doc_id]
                results.append({
                    "id": doc_id,
                    "url": doc["url"],
                    "title": doc["title"],
                    "snippet": make_snippet(doc["content"], terms),
                    "score": round(score, 4),
                })
            return total, results

    def stats(self) -> dict:
        with self._lock:
            return {"documents": len(self._docs), "terms": len(self._postings)}

    # ---------- persistence ----------
    def save(self) -> None:
        if not self.path:
            return
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            payload = [
                {"url": d["url"], "title": d["title"], "content": d["content"]}
                for d in self._docs.values()
            ]
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            os.replace(tmp, self.path)  # atomic: never leaves a half-written file

    def load(self) -> int:
        if not self.path or not self.path.exists():
            return 0
        for d in json.loads(self.path.read_text(encoding="utf-8")):
            self.add(d["url"], d["title"], d["content"])
        return len(self._docs)


def make_snippet(content: str, terms: list[str], width: int = 220) -> str:
    lower = content.lower()
    hits = [p for p in (lower.find(t) for t in terms) if p != -1]
    start = max(min(hits) - 80, 0) if hits else 0
    snippet = content[start: start + width].strip()
    return ("…" if start > 0 else "") + snippet + ("…" if start + width < len(content) else "")


# Single shared instance used by the API.
index = SearchIndex(path="data/index.json")