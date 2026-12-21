"""Loader behaviour: idempotent reloads, quarantine, upstream gaps, corrupt files.

These tests use a fake fetcher that writes small hand-built gzip files, so they
need no network. The records are test fixtures, not data.
"""

import gzip
import json
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import pytest

from ingest.load_gharchive import Fetched, hour_file_name, run

H0 = datetime(2026, 12, 1, 0, tzinfo=timezone.utc)
H1 = datetime(2026, 12, 1, 1, tzinfo=timezone.utc)
H2 = datetime(2026, 12, 1, 2, tzinfo=timezone.utc)


def event(eid, hour, minute=0, repo=None, etype="IssuesEvent"):
    return {
        "id": str(eid),
        "type": etype,
        "actor": {"id": 1, "login": "someone"},
        "repo": repo if repo is not None else {"id": 2, "name": "o/r"},
        "payload": {"action": "opened"},
        "public": True,
        "created_at": f"{hour:%Y-%m-%dT%H}:{minute:02d}:00Z",
    }


def write_gz(path: Path, lines):
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        for line in lines:
            fh.write((line if isinstance(line, str) else json.dumps(line)) + "\n")


def make_fetcher(files: dict, missing: set = frozenset(), corrupt: set = frozenset()):
    """files maps hour -> list of records/lines."""

    def fetch(hour, cache_dir):
        name = hour_file_name(hour)
        if hour in missing:
            return Fetched(hour, name, None, 404)
        path = cache_dir / name
        if hour in corrupt:
            path.write_bytes(b"\x1f\x8b\x08\x00 definitely not a complete gzip stream")
        else:
            write_gz(path, files[hour])
        return Fetched(hour, name, path, 200)

    return fetch


@pytest.fixture
def setup(tmp_path):
    db = tmp_path / "test.duckdb"
    cache = tmp_path / "cache"
    files = {
        H0: [
            event(1, H0),
            event(2, H0, 5),
            event(2, H0, 5),  # exact duplicate line, as seen upstream
            event(3, H0, 10, repo={}),  # broken contract: empty repo
            "{not json",
            event(4, H1),  # created_at outside its file's hour
        ],
        H1: [event(10, H1), event(11, H1, 30)],
    }
    return db, cache, files


def table_counts(db):
    con = duckdb.connect(str(db), read_only=True)
    try:
        return {
            t: con.execute(f"select count(*) from raw.{t}").fetchone()[0]
            for t in ("github_events", "github_events_quarantine", "load_manifest")
        }
    finally:
        con.close()


def test_quarantine_and_manifest(setup):
    db, cache, files = setup
    run(H0, H2, db, cache, fetcher=make_fetcher(files, missing={H2}), workers=1)

    con = duckdb.connect(str(db), read_only=True)
    manifest = {
        r[0].hour: r[1:]
        for r in con.execute(
            "select source_hour, status, http_status, rows_read, rows_accepted, rows_quarantined "
            "from raw.load_manifest"
        ).fetchall()
    }
    reasons = sorted(r[0] for r in con.execute("select violations from raw.github_events_quarantine").fetchall())
    con.close()

    # H0: 6 lines read; 3 accepted (ids 1, 2, 2 - the duplicate is landed and removed in staging); 3 quarantined.
    assert manifest[0] == ("loaded", 200, 6, 3, 3)
    assert manifest[1] == ("loaded", 200, 2, 2, 0)
    # A 404 is recorded explicitly, never treated as zero events.
    assert manifest[2] == ("missing_upstream", 404, 0, 0, 0)
    assert reasons == ["invalid_json", "missing:repo.id; missing:repo.name", "rule:created_at_within_source_hour"]


def test_reload_is_idempotent(setup):
    db, cache, files = setup
    fetcher = make_fetcher(files, missing={H2})
    run(H0, H2, db, cache, fetcher=fetcher, workers=1)
    first = table_counts(db)

    # Second run skips hours already loaded...
    results = run(H0, H2, db, cache, fetcher=fetcher, workers=1)
    assert {r["status"] for r in results if r["hour"] != "2026-12-01 02:00:00"} == {"skipped_already_loaded"}
    assert table_counts(db) == first

    # ...and a forced reload replaces rows instead of appending duplicates.
    run(H0, H2, db, cache, fetcher=fetcher, workers=1, force=True)
    assert table_counts(db) == first


def test_missing_hour_is_retried_on_next_run(setup):
    db, cache, files = setup
    run(H1, H2, db, cache, fetcher=make_fetcher(files | {H2: [event(20, H2)]}, missing={H2}), workers=1)
    # Upstream publishes the hour later: the next run picks it up.
    run(H1, H2, db, cache, fetcher=make_fetcher(files | {H2: [event(20, H2)]}), workers=1)
    con = duckdb.connect(str(db), read_only=True)
    status = con.execute("select status from raw.load_manifest where hour(source_hour) = 2").fetchone()[0]
    con.close()
    assert status == "loaded"


def test_corrupt_file_is_marked_failed_and_cache_dropped(setup):
    db, cache, files = setup
    results = run(H0, H1, db, cache, fetcher=make_fetcher(files, corrupt={H1}), workers=1)
    by_hour = {r["hour"]: r for r in results}
    assert by_hour["2026-12-01 01:00:00"]["status"] == "failed"
    assert by_hour["2026-12-01 00:00:00"]["status"] == "loaded"
    # The bad cache file is deleted so the next run downloads it again.
    assert not (cache / hour_file_name(H1)).exists()
    con = duckdb.connect(str(db), read_only=True)
    assert con.execute("select count(*) from raw.github_events where hour(_source_hour) = 1").fetchone()[0] == 0
    con.close()
