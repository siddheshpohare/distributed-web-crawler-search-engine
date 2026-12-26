import time

from search.indexer import SearchIndex


def make():
    i = SearchIndex()
    i.add(1, "https://a.com", "Python web crawler", "A crawler fetches pages and extracts links.")
    i.add(2, "https://b.com", "Cooking pasta", "Boil water, add salt, cook pasta.")
    i.add(3, "https://c.com", "FastAPI guide", "FastAPI is a Python framework for APIs.")
    return i


def test_ranking_and_ids():
    total, results = make().search("python crawler")
    assert total == 2 and [r["id"] for r in results] == [1, 3]


def test_stopword_only_query_is_empty():
    assert make().search("the of") == (0, [])


def test_reindex_replaces_old_terms():
    i = make()
    i.add(2, "https://b.com", "Cooking", "Nothing here")
    assert i.search("pasta") == (0, [])
    assert i.stats()["documents"] == 3


def test_remove_and_swap():
    i = make()
    assert i.remove(2) and not i.remove(2)
    fresh = SearchIndex()
    fresh.add(9, "https://z.com", "Zed", "zebra")
    i.replace_with(fresh)
    assert i.search("zebra")[0] == 1 and i.search("python")[0] == 0


def test_reindex_cost_does_not_scale_with_vocabulary():
    import random, string
    words = ["".join(random.choices(string.ascii_lowercase, k=6)) for _ in range(40_000)]
    i = SearchIndex()
    for d in range(300):
        i.add(d, f"u{d}", "t", " ".join(random.sample(words, 200)))
    start = time.time()
    for d in range(300):
        i.add(d, f"u{d}", "t", " ".join(random.sample(words, 200)))
    assert time.time() - start < 0.5      # was ~1.35 s with the O(vocabulary) scan


def test_default_scoring_is_still_tfidf():
    assert SearchIndex().scoring == "tfidf"


def test_bm25_saturates_repeats_and_penalises_long_pages():
    i = SearchIndex(scoring="bm25")
    i.add(1, "u1", "", "crawler " * 3 + "filler " * 3)               # short, focused
    i.add(2, "u2", "", "crawler " + "filler " * 200)                  # one mention buried in a long page
    i.add(3, "u3", "", "crawler " * 60 + "filler " * 3)               # keyword stuffing: 20x the term count
    total, results = i.search("crawler")
    scores = {r["id"]: r["score"] for r in results}
    assert total == 3 and results[-1]["id"] == 2                      # the long, diluted page ranks last
    assert scores[3] < 1.5 * scores[1]                                # 20x the repeats buys far less than 20x the score


def test_stemmer_applies_to_documents_and_queries():
    crude = lambda t: t[:-1] if t.endswith("s") else t
    i = SearchIndex(stemmer=crude)
    i.add(1, "u", "", "web crawlers fetch pages")
    assert i.search("crawler")[0] == 1 and i.search("page")[0] == 1
    assert SearchIndex().search("crawler")[0] == 0


def test_bm25_length_bookkeeping_survives_updates_and_removals():
    i = SearchIndex(scoring="bm25")
    i.add(1, "u1", "", "alpha beta gamma"); i.add(2, "u2", "", "alpha delta")
    before = i._total_length
    i.add(1, "u1", "", "alpha beta gamma")                            # re-add must not double count
    assert i._total_length == before
    i.remove(2)
    assert i._total_length == i._docs[1]["length"]
