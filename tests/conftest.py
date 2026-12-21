"""Shared fixtures. Integration tests need a loaded warehouse and a completed
`dbt build`, and are skipped otherwise."""

import os
from pathlib import Path

import duckdb
import pytest

ROOT = Path(__file__).resolve().parents[1]
DB = Path(os.environ.get("WAREHOUSE_PATH", ROOT / "warehouse.duckdb"))


def warehouse_ready() -> bool:
    if not DB.exists():
        return False
    con = duckdb.connect(str(DB), read_only=True)
    try:
        con.execute("select 1 from metrics.metrics_active_developers_daily limit 1")
        return True
    except duckdb.Error:
        return False
    finally:
        con.close()


@pytest.fixture(scope="session")
def warehouse():
    if not warehouse_ready():
        pytest.skip("warehouse not built: run the loader and `dbt build` first")
    con = duckdb.connect(str(DB), read_only=True)
    yield con
    con.close()


@pytest.fixture(scope="session")
def independent(warehouse):
    """Every number recomputed from the raw files in plain Python (tests/independent.py). Computed once per run."""
    from independent import compute

    return compute(warehouse)
