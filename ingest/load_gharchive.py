"""Land GitHub Archive hourly event files into DuckDB, enforcing a source contract.

What this does, in order:
  1. Works out every hour in the requested window, downloading each hourly
     file in parallel into a local cache (data/raw/). A 404 from upstream is
     recorded as `missing_upstream`, never treated as "zero events".
  2. Checks every record against contracts/github_events.yml. Records that
     pass go to raw.github_events; failures go to raw.github_events_quarantine
     with the reasons.
  3. Writes one raw.load_manifest row per requested hour (loaded / missing /
     failed, with row counts), which dbt uses for completeness tests.

Reloading an hour replaces only that hour's rows, so running the loader twice
leaves the same data (tests/test_ingest.py checks this).

Usage:
    python -m ingest.load_gharchive --start 2026-12-01T00 --end 2026-12-07T23
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import tempfile
import time
import urllib.error
import urllib.request
import uuid
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import duckdb
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = PROJECT_ROOT / "warehouse.duckdb"
DEFAULT_CACHE = PROJECT_ROOT / "data" / "raw"
DEFAULT_CONTRACT = PROJECT_ROOT / "contracts" / "github_events.yml"
SOURCE_URL = "https://data.gharchive.org/{name}"

ISO_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
DIGITS = re.compile(r"^\d+$")
REPO_NAME = re.compile(r"^[^/\s]+/[^/\s]+$")

# Payload fields kept at landing. Everything else in `payload` is dropped to
# keep the warehouse small; the cached source files keep the full record.
PAYLOAD_SCALARS = ("action", "number", "ref_type")
PAYLOAD_OBJECTS = {
    "pull_request": ("id", "number", "merged", "state"),
    "review": ("id", "state"),
    "issue": ("id", "number"),
    "comment": ("id",),
    "release": ("id", "tag_name"),
    "forkee": ("id",),
}

JSON_TYPES = {
    "string": lambda v: isinstance(v, str),
    # bool is a subclass of int in Python; a boolean is not a valid integer here.
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "object": lambda v: isinstance(v, dict),
}


# --------------------------------------------------------------------------- #
# Contract
# --------------------------------------------------------------------------- #
def load_contract(path: Path = DEFAULT_CONTRACT) -> dict:
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


_MISSING = object()


def _get_path(record: dict, dotted: str):
    cur = record
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return _MISSING
        cur = cur[part]
    return cur


def validate_record(record, source_hour: datetime, contract: dict) -> list[str]:
    """Return the list of contract violations for one record ([] means valid)."""
    if not isinstance(record, dict):
        return ["record_not_object"]

    violations: list[str] = []
    for field, expected in contract["required_fields"].items():
        value = _get_path(record, field)
        if value is _MISSING or value is None:
            violations.append(f"missing:{field}")
        elif not JSON_TYPES[expected](value):
            violations.append(f"type:{field}:expected_{expected}")

    for field, expected in contract.get("optional_fields", {}).items():
        value = _get_path(record, field)
        if value is not _MISSING and value is not None and not JSON_TYPES[expected](value):
            violations.append(f"type:{field}:expected_{expected}")

    if violations:  # rule checks below assume the types are right
        return violations

    if not DIGITS.match(record["id"]):
        violations.append("rule:id_is_numeric_string")
    if record["actor"]["id"] <= 0 or record["repo"]["id"] <= 0:
        violations.append("rule:positive_ids")
    if not REPO_NAME.match(record["repo"]["name"]):
        violations.append("rule:repo_name_owner_slash_name")
    created = record["created_at"]
    if not ISO_UTC.match(created):
        violations.append("rule:created_at_iso8601_utc")
    else:
        ts = datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        if not (source_hour <= ts < source_hour + timedelta(hours=1)):
            violations.append("rule:created_at_within_source_hour")
    return violations


def project_payload(payload) -> dict:
    """Keep only the payload fields that downstream models read."""
    if not isinstance(payload, dict):
        return {}
    out = {k: payload[k] for k in PAYLOAD_SCALARS if k in payload}
    for key, fields in PAYLOAD_OBJECTS.items():
        obj = payload.get(key)
        if isinstance(obj, dict):
            out[key] = {f: obj[f] for f in fields if f in obj}
            if key == "issue":
                # An issue comment on a PR carries issue.pull_request; keep the flag only.
                out[key]["is_pull_request"] = "pull_request" in obj
    return out


# --------------------------------------------------------------------------- #
# Download
# --------------------------------------------------------------------------- #
def hour_file_name(hour: datetime) -> str:
    # GH Archive names hours without zero padding: 2026-12-01-0.json.gz
    return f"{hour:%Y-%m-%d}-{hour.hour}.json.gz"


def hours_in_window(start: datetime, end: datetime) -> list[datetime]:
    if end < start:
        raise ValueError("end must be >= start")
    hours, cur = [], start
    while cur <= end:
        hours.append(cur)
        cur += timedelta(hours=1)
    return hours


@dataclass
class Fetched:
    hour: datetime
    name: str
    path: Path | None
    http_status: int | None
    error: str | None = None


def fetch_hour(hour: datetime, cache_dir: Path, retries: int = 3) -> Fetched:
    name = hour_file_name(hour)
    target = cache_dir / name
    if target.exists() and target.stat().st_size > 0:
        return Fetched(hour, name, target, 200)

    url = SOURCE_URL.format(name=name)
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "dev-activity-warehouse/1.0"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                tmp = target.with_suffix(".part")
                with open(tmp, "wb") as fh:
                    while chunk := resp.read(1 << 20):
                        fh.write(chunk)
                os.replace(tmp, target)
                return Fetched(hour, name, target, resp.status)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return Fetched(hour, name, None, 404)
            last_err = f"HTTP {exc.code}"
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = repr(exc)
        time.sleep(2**attempt)
    return Fetched(hour, name, None, None, error=last_err)


# --------------------------------------------------------------------------- #
# Load
# --------------------------------------------------------------------------- #
DDL = """
create schema if not exists raw;

create table if not exists raw.github_events (
    event_id        varchar   not null,
    event_type      varchar   not null,
    actor_id        bigint    not null,
    actor_login     varchar   not null,
    repo_id         bigint    not null,
    repo_name       varchar   not null,
    org_id          bigint,
    org_login       varchar,
    is_public       boolean   not null,
    created_at      timestamp not null,
    payload         json,
    _source_file    varchar   not null,
    _source_hour    timestamp not null,
    _loaded_at      timestamp not null,
    _batch_id       varchar   not null
);

create table if not exists raw.github_events_quarantine (
    _source_file    varchar   not null,
    _source_hour    timestamp not null,
    line_number     integer   not null,
    violations      varchar   not null,
    raw_record      varchar,
    _loaded_at      timestamp not null,
    _batch_id       varchar   not null
);

create table if not exists raw.load_manifest (
    source_hour       timestamp not null,
    source_file       varchar   not null,
    status            varchar   not null,  -- loaded | missing_upstream | failed
    http_status       integer,
    error             varchar,
    rows_read         integer   not null,
    rows_accepted     integer   not null,
    rows_quarantined  integer   not null,
    contract_version  integer   not null,
    _loaded_at        timestamp not null,
    _batch_id         varchar   not null
);
"""

EVENT_COLUMNS = {
    "event_id": "VARCHAR",
    "event_type": "VARCHAR",
    "actor_id": "BIGINT",
    "actor_login": "VARCHAR",
    "repo_id": "BIGINT",
    "repo_name": "VARCHAR",
    "org_id": "BIGINT",
    "org_login": "VARCHAR",
    "is_public": "BOOLEAN",
    "created_at": "TIMESTAMP",
    "payload": "JSON",
    "_source_file": "VARCHAR",
    "_source_hour": "TIMESTAMP",
    "_loaded_at": "TIMESTAMP",
    "_batch_id": "VARCHAR",
}


def _naive(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def parse_hour_file(path: Path, hour: datetime, contract: dict, loaded_at: str, batch_id: str):
    """Yield ('ok', row) or ('bad', row) for each line in one hourly file."""
    name = path.name
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, start=1):
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                violations = ["invalid_json"]
                rec = None
            else:
                violations = validate_record(rec, hour, contract)
            if violations:
                yield "bad", {
                    "_source_file": name,
                    "_source_hour": _naive(hour),
                    "line_number": line_no,
                    "violations": "; ".join(violations),
                    "raw_record": line[:10_000],
                    "_loaded_at": loaded_at,
                    "_batch_id": batch_id,
                }
                continue
            org = rec.get("org") or {}
            yield "ok", {
                "event_id": rec["id"],
                "event_type": rec["type"],
                "actor_id": rec["actor"]["id"],
                "actor_login": rec["actor"]["login"],
                "repo_id": rec["repo"]["id"],
                "repo_name": rec["repo"]["name"],
                "org_id": org.get("id"),
                "org_login": org.get("login"),
                "is_public": rec["public"],
                "created_at": rec["created_at"].replace("T", " ").rstrip("Z"),
                "payload": project_payload(rec.get("payload")),
                "_source_file": name,
                "_source_hour": _naive(hour),
                "_loaded_at": loaded_at,
                "_batch_id": batch_id,
            }


def _columns_sql(cols: dict) -> str:
    return "{" + ", ".join(f"'{k}': '{v}'" for k, v in cols.items()) + "}"


def load_hour(con, fetched: Fetched, contract: dict, loaded_at: str, batch_id: str) -> dict:
    hour_sql = _naive(fetched.hour)
    stats = {"rows_read": 0, "rows_accepted": 0, "rows_quarantined": 0}
    status, error = "loaded", None

    if fetched.http_status == 404:
        status = "missing_upstream"
    elif fetched.path is None:
        status, error = "failed", fetched.error

    con.execute("begin")
    try:
        con.execute("delete from raw.github_events where _source_hour = ?", [hour_sql])
        con.execute("delete from raw.github_events_quarantine where _source_hour = ?", [hour_sql])
        con.execute("delete from raw.load_manifest where source_hour = ?", [hour_sql])

        if status == "loaded":
            with tempfile.TemporaryDirectory() as td:
                ok_path, bad_path = Path(td) / "ok.ndjson", Path(td) / "bad.ndjson"
                try:
                    with open(ok_path, "w", encoding="utf-8") as ok, open(bad_path, "w", encoding="utf-8") as bad:
                        for kind, row in parse_hour_file(fetched.path, fetched.hour, contract, loaded_at, batch_id):
                            stats["rows_read"] += 1
                            if kind == "ok":
                                stats["rows_accepted"] += 1
                                ok.write(json.dumps(row) + "\n")
                            else:
                                stats["rows_quarantined"] += 1
                                bad.write(json.dumps(row) + "\n")
                except (OSError, EOFError, zlib.error, UnicodeDecodeError) as exc:
                    # Corrupt/truncated download: drop the cache file so the next run refetches it.
                    fetched.path.unlink(missing_ok=True)
                    raise _CorruptFile(repr(exc)) from exc

                if stats["rows_accepted"]:
                    con.execute(
                        "insert into raw.github_events select * from read_json(?, format='newline_delimited', "
                        f"columns={_columns_sql(EVENT_COLUMNS)})",
                        [ok_path.as_posix()],
                    )
                if stats["rows_quarantined"]:
                    con.execute(
                        "insert into raw.github_events_quarantine select * from read_json(?, "
                        "format='newline_delimited', columns={'_source_file':'VARCHAR','_source_hour':'TIMESTAMP',"
                        "'line_number':'INTEGER','violations':'VARCHAR','raw_record':'VARCHAR',"
                        "'_loaded_at':'TIMESTAMP','_batch_id':'VARCHAR'})",
                        [bad_path.as_posix()],
                    )
    except _CorruptFile as exc:
        con.execute("rollback")
        con.execute("begin")
        con.execute("delete from raw.load_manifest where source_hour = ?", [hour_sql])
        status, error = "failed", f"corrupt_file: {exc}"
        stats = {"rows_read": 0, "rows_accepted": 0, "rows_quarantined": 0}
    except Exception:
        con.execute("rollback")
        raise

    con.execute(
        "insert into raw.load_manifest values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            hour_sql,
            fetched.name,
            status,
            fetched.http_status,
            error,
            stats["rows_read"],
            stats["rows_accepted"],
            stats["rows_quarantined"],
            contract["version"],
            loaded_at,
            batch_id,
        ],
    )
    con.execute("commit")
    return {"hour": hour_sql, "status": status, **stats}


class _CorruptFile(Exception):
    pass


def already_loaded(con, hours: list[datetime]) -> set[str]:
    rows = con.execute(
        "select strftime(source_hour, '%Y-%m-%d %H:%M:%S') from raw.load_manifest where status = 'loaded'"
    ).fetchall()
    wanted = {_naive(h) for h in hours}
    return {r[0] for r in rows} & wanted


def run(
    start: datetime,
    end: datetime,
    db_path: Path = DEFAULT_DB,
    cache_dir: Path = DEFAULT_CACHE,
    contract_path: Path = DEFAULT_CONTRACT,
    force: bool = False,
    workers: int = 8,
    fetcher=fetch_hour,
) -> list[dict]:
    contract = load_contract(contract_path)
    cache_dir.mkdir(parents=True, exist_ok=True)
    hours = hours_in_window(start, end)
    batch_id = uuid.uuid4().hex[:12]
    loaded_at = _naive(datetime.now(timezone.utc))

    con = duckdb.connect(str(db_path))
    try:
        con.execute(DDL)
        skip = set() if force else already_loaded(con, hours)
        todo = [h for h in hours if _naive(h) not in skip]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            fetched = list(pool.map(lambda h: fetcher(h, cache_dir), todo))
        results = [load_hour(con, f, contract, loaded_at, batch_id) for f in fetched]
    finally:
        con.close()

    for h in sorted(skip):
        results.append({"hour": h, "status": "skipped_already_loaded"})
    return sorted(results, key=lambda r: r["hour"])


def _parse_hour(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H").replace(tzinfo=timezone.utc)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--start", default="2026-12-01T00", help="first hour, UTC, YYYY-MM-DDTHH")
    p.add_argument("--end", default="2026-12-07T23", help="last hour, UTC, inclusive")
    p.add_argument("--db", default=os.environ.get("WAREHOUSE_PATH", str(DEFAULT_DB)))
    p.add_argument("--cache", default=str(DEFAULT_CACHE))
    p.add_argument("--force", action="store_true", help="reload hours already in the manifest")
    p.add_argument("--workers", type=int, default=8)
    args = p.parse_args(argv)

    results = run(_parse_hour(args.start), _parse_hour(args.end), Path(args.db), Path(args.cache),
                  force=args.force, workers=args.workers)
    by_status: dict[str, int] = {}
    for r in results:
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
    accepted = sum(r.get("rows_accepted", 0) for r in results)
    quarantined = sum(r.get("rows_quarantined", 0) for r in results)
    print(f"hours: {len(results)}  {by_status}")
    print(f"rows accepted: {accepted:,}  quarantined: {quarantined:,}")
    for r in results:
        if r["status"] not in ("loaded", "skipped_already_loaded"):
            print(f"  {r['hour']}  {r['status']}")
    return 1 if by_status.get("failed") else 0


if __name__ == "__main__":
    raise SystemExit(main())
