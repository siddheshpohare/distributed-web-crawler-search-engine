"""In-memory inverted index with TF-IDF ranking.

PostgreSQL (the `pages` table) is the source of truth. This index is a fast
derived view: it is rebuilt from the database on startup and updated by the
crawler as each page is saved. Documents are keyed by the page's database id,
so search results line up with /api/v1/pages/{id}.

Note: the index lives in one process. Running several uvicorn workers gives
each its own copy; that is solved later by Redis / OpenSearch (Phases 3-7).
"""
import math
import re
import threading
from collections import Counter

TOKEN_RE = re.compile(r"[a-z0-9]+")
STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "if", "in",
    "into", "is", "it", "no", "not", "of", "on", "or", "such", "that", "the",
    "their", "then", "there", "these", "they", "this", "to", "was", "will", "with",
}
TITLE_BOOST = 3  # a word in the title counts as 3 occurrences


def tokenize(text: str) -> list[str]:
    return [t for t in TOKEN_RE.findall(text.lower()) if len(t) > 1 and t not in STOPWORDS]


class SearchIndex:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._docs: dict[int, dict] = {}                # id -> {url, title, content, length, terms}
        self._postings: dict[str, dict[int, int]] = {}  # term -> {doc_id: term frequency}

    # ---------- writes ----------
    def add(self, doc_id: int, url: str, title: str, content: str) -> None:
        """Index a page; replaces the previous version if `doc_id` exists."""
        counts = Counter(tokenize(content))
        for term in tokenize(title):
            counts[term] += TITLE_BOOST
        with self._lock:
            self._remove_postings(doc_id)
            for term, tf in counts.items():
                self._postings.setdefault(term, {})[doc_id] = tf
            self._docs[doc_id] = {
                "url": url,
                "title": title or url,
                "content": content,
                "length": max(sum(counts.values()), 1),
                "terms": tuple(counts),   # lets us un-index in O(terms of this doc)
            }

    def remove(self, doc_id: int) -> bool:
        with self._lock:
            if doc_id not in self._docs:
                return False
            self._remove_postings(doc_id)
            del self._docs[doc_id]
            return True

    def _remove_postings(self, doc_id: int) -> None:
        doc = self._docs.get(doc_id)
        if not doc:
            return
        for term in doc["terms"]:
            postings = self._postings.get(term)
            if postings is not None:
                postings.pop(doc_id, None)
                if not postings:
                    del self._postings[term]

    def replace_with(self, other: "SearchIndex") -> None:
        """Atomically swap in the contents of a freshly built index."""
        with self._lock, other._lock:
            self._docs, self._postings = other._docs, other._postings

    # ---------- reads ----------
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
                key=lambda pair: (-pair[0], pair[1]),
            )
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
            return len(ranked), results

    def stats(self) -> dict:
        with self._lock:
            return {"documents": len(self._docs), "terms": len(self._postings)}


def make_snippet(content: str, terms: list[str], width: int = 220) -> str:
    lower = content.lower()
    hits = [p for p in (lower.find(t) for t in terms) if p != -1]
    start = max(min(hits) - 80, 0) if hits else 0
    snippet = content[start: start + width].strip()
    return ("…" if start > 0 else "") + snippet + ("…" if start + width < len(content) else "")


# Single shared instance used by the API and the crawler.
index = SearchIndex()
