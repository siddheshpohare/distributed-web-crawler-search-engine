import os
import tempfile

# Must be set before any `api.*` module is imported (the engine is created at import time).
_DB = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{_DB}"

import functools
import http.server
import threading

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    root = tmp_path_factory.mktemp("site")
    (root / "private").mkdir()
    (root / "index.html").write_text(
        '<title>Home</title><body>Welcome to distributed systems.'
        '<a href="/a.html">A</a> <a href="/A.html?utm_source=x">dup</a> <a href="/big.bin">bin</a>'
        '<a href="/private/x.html">private</a> <a href="/missing">dead</a></body>')
    (root / "a.html").write_text("<title>Page A</title><body>Raft consensus explained simply</body>")
    (root / "private" / "x.html").write_text("<title>Secret</title><body>hidden</body>")
    (root / "robots.txt").write_text("User-agent: *\nDisallow: /private/\n")
    (root / "big.bin").write_bytes(b"\0" * 3_000_000)
    (root / "huge.html").write_text("<body>" + "word " * 1_000_000 + "</body>")

    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):                          # keep test output clean
            pass

    handler = functools.partial(QuietHandler, directory=str(root))
    class QuietServer(http.server.ThreadingHTTPServer):
        def handle_error(self, request, client_address):      # client hanging up early is expected (size cap)
            pass

    server = QuietServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture(scope="module")
def client():
    from api.main import app
    with TestClient(app) as c:
        yield c
