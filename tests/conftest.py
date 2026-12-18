import os
import tempfile

# Must be set before any `api.*` module is imported (the engine is created at import time).
_DB = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{_DB}"
