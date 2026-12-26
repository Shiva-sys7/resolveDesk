"""Policy search quality: first version (all words must match) against the current one."""

import json
from pathlib import Path

from resolvedesk import kb
from resolvedesk.config import Settings
from resolvedesk.db import make_pool

from .dataset import CASES
from .run import RESULTS, reset


def score(search, conn, cases) -> dict:
    ranks = []
    for c in cases:
        slugs = [h["slug"] for h in search(conn, c.body, 3)]
        ranks.append(slugs.index(c.kb) + 1 if c.kb in slugs else 0)
    n = len(ranks)
    return {
        "queries": n,
        "recall_at_1": round(sum(r == 1 for r in ranks) / n, 4),
        "recall_at_3": round(sum(r > 0 for r in ranks) / n, 4),
        "missed": [c.body for c, r in zip(cases, ranks, strict=True) if not r],
    }


def main() -> None:
    url = Settings().database_url
    url = url if url.endswith("_test") else url + "_test"
    reset(url)
    pool = make_pool(url)
    cases = [c for c in CASES if c.kb]
    with pool.connection() as conn:
        docs = kb.load(conn)
        out = {
            "articles": docs,
            "all_words": score(kb.search_strict, conn, cases),
            "any_word_ranked": score(kb.search, conn, cases),
        }
    pool.close()
    RESULTS.mkdir(exist_ok=True)
    Path(RESULTS / "retrieval.json").write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
