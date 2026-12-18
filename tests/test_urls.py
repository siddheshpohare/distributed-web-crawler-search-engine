from crawler.frontier import Frontier
from crawler.parser import extract_links, parse_page
from crawler.urls import has_binary_extension, normalize_url


def test_equivalent_urls_collapse():
    variants = [
        "https://EXAMPLE.com/x", "https://example.com/x", "https://example.com:443/x",
        "https://example.com/x#frag", "https://example.com/x/", "https://example.com/x?utm_source=a",
        "https://user:pw@example.com/x",
    ]
    assert {normalize_url(v) for v in variants} == {"https://example.com/x"}


def test_paths_stay_case_sensitive_and_root_kept():
    assert normalize_url("https://example.com/About") != normalize_url("https://example.com/about")
    assert normalize_url("https://example.com") == "https://example.com/"


def test_query_params_sorted_real_params_kept():
    assert normalize_url("https://e.com/p?b=2&a=1&fbclid=z") == "https://e.com/p?a=1&b=2"


def test_bad_urls_rejected():
    for bad in ["mailto:a@b.c", "javascript:alert(1)", "ftp://e.com/x", "http://", "https://e.com:notaport/"]:
        assert normalize_url(bad) is None


def test_binary_links_dropped_by_parser():
    html = '<a href="/a.pdf">x</a><a href="/i.PNG">y</a><a href="/page">z</a>'
    assert extract_links(html, "https://e.com/") == ["https://e.com/page"]


def test_frontier_dedups_variants():
    f = Frontier()
    added = [f.add(u) for u in ["https://E.com/a", "https://e.com/a/", "https://e.com/a?utm_x=1"]]
    assert added == [True, False, False]


def test_parse_page_extracts_text_without_scripts():
    page = parse_page("<title> T </title><script>evil()</script><body>Hello <b>world</b></body>", "https://e.com/")
    assert page.title == "T" and page.text.endswith("Hello world") and "evil" not in page.text
