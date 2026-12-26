import re
from pathlib import Path

from psycopg import Connection

KB_DIR = Path(__file__).resolve().parents[2] / "kb"


def load(conn: Connection, folder: Path = KB_DIR) -> int:
    docs = sorted(folder.glob("*.md"))
    for path in docs:
        head, _, body = path.read_text().partition("\n")
        conn.execute(
            """INSERT INTO kb_docs (slug, title, body) VALUES (%s,%s,%s)
               ON CONFLICT (slug) DO UPDATE SET title=EXCLUDED.title, body=EXCLUDED.body""",
            (path.stem, head.lstrip("# ").strip(), body.strip()),
        )
    return len(docs)


def search(conn: Connection, query: str, limit: int = 3) -> list[dict]:
    """Full-text search that matches ANY query word, ranked by weighted relevance.

    Postgres's own websearch_to_tsquery requires every word, which returns nothing for the
    long, chatty queries that agents write. `make eval-retrieval` measures the difference.
    """
    words = list(dict.fromkeys(re.findall(r"[a-z0-9]+", query.lower())))[:40]
    if not words:
        return []
    return conn.execute(
        """WITH q AS (SELECT to_tsquery('english', %s) AS q)
           SELECT slug, title, body, ts_rank(tsv, q.q, 1) AS score FROM kb_docs, q
           WHERE tsv @@ q.q ORDER BY score DESC, slug LIMIT %s""",
        (" | ".join(words), limit),
    ).fetchall()


def search_strict(conn: Connection, query: str, limit: int = 3) -> list[dict]:
    """The obvious first version, kept so the eval can compare against it."""
    return conn.execute(
        """SELECT slug, title, body FROM kb_docs, websearch_to_tsquery('english', %s) q
           WHERE tsv @@ q ORDER BY ts_rank(tsv, q) DESC, slug LIMIT %s""",
        (query, limit),
    ).fetchall()
