import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
BASE = os.environ.get("DATABASE_URL", "postgresql://resolve:resolve@localhost:5432/resolve")
URL = BASE if BASE.endswith("_test") else BASE + "_test"
os.environ["DATABASE_URL"] = URL

from evals.run import reset  # noqa: E402

from resolvedesk import kb  # noqa: E402
from resolvedesk.db import make_pool  # noqa: E402


@pytest.fixture
def pool():
    reset(URL)
    p = make_pool(URL)
    with p.connection() as conn:
        kb.load(conn)
    yield p
    p.close()
