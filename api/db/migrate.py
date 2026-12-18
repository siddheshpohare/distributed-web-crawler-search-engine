"""
migrate.py — tiny stop-gap schema upgrade.

`Base.metadata.create_all()` creates missing TABLES but never adds columns to
an existing one. This adds columns introduced after Phase 2 so an existing
database keeps working. Replace with Alembic in a later phase.
"""

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine


def ensure_columns(engine: Engine) -> None:
    existing = {c["name"] for c in inspect(engine).get_columns("pages")}
    if "content" not in existing:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE pages ADD COLUMN content TEXT"))
