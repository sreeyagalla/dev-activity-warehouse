"""Unit tests for the source contract check and payload projection."""

from datetime import datetime, timezone

import pytest

from ingest.load_gharchive import hour_file_name, hours_in_window, load_contract, project_payload, validate_record

HOUR = datetime(2026, 12, 1, 15, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def contract():
    return load_contract()


def good_record(**overrides):
    rec = {
        "id": "21878586357",
        "type": "PullRequestEvent",
        "actor": {"id": 49699333, "login": "dependabot[bot]"},
        "repo": {"id": 286068104, "name": "owner/repo"},
        "payload": {"action": "opened"},
        "public": True,
        "created_at": "2026-12-01T15:00:00Z",
    }
    rec.update(overrides)
    return rec


def test_valid_record_passes(contract):
    assert validate_record(good_record(), HOUR, contract) == []


def test_empty_repo_object_is_rejected(contract):
    # Real upstream defect: 18 ForkEvents in 2026-12-01..07 arrived with "repo": {}.
    violations = validate_record(good_record(repo={}), HOUR, contract)
    assert violations == ["missing:repo.id", "missing:repo.name"]


@pytest.mark.parametrize(
    "overrides, expected",
    [
        ({"id": 123}, "type:id:expected_string"),
        ({"id": "12a3"}, "rule:id_is_numeric_string"),
        ({"public": "true"}, "type:public:expected_boolean"),
        ({"actor": {"id": True, "login": "x"}}, "type:actor.id:expected_integer"),  # bool is not an integer
        ({"actor": {"id": 0, "login": "x"}}, "rule:positive_ids"),
        ({"repo": {"id": 1, "name": "no-slash"}}, "rule:repo_name_owner_slash_name"),
        ({"created_at": "2026-12-01 15:00:00"}, "rule:created_at_iso8601_utc"),
        ({"created_at": "2026-12-01T16:00:00Z"}, "rule:created_at_within_source_hour"),
        ({"created_at": "2026-12-01T14:59:59Z"}, "rule:created_at_within_source_hour"),
        ({"org": {"id": "1", "login": "o"}}, "type:org.id:expected_integer"),
    ],
)
def test_contract_violations(contract, overrides, expected):
    assert expected in validate_record(good_record(**overrides), HOUR, contract)


def test_missing_required_field(contract):
    rec = good_record()
    del rec["created_at"]
    assert "missing:created_at" in validate_record(rec, HOUR, contract)


def test_null_optional_org_is_allowed(contract):
    assert validate_record(good_record(org=None), HOUR, contract) == []


def test_non_object_record(contract):
    assert validate_record(["not", "a", "dict"], HOUR, contract) == ["record_not_object"]


def test_payload_projection_keeps_only_needed_fields():
    payload = {
        "action": "merged",
        "number": 7,
        "pull_request": {"id": 5, "number": 7, "head": {"sha": "abc"}, "base": {}},
        "issue": {"id": 9, "number": 3, "pull_request": {"url": "..."}, "body": "long text"},
        "review": {"id": 11, "state": "approved", "body": "lgtm"},
    }
    assert project_payload(payload) == {
        "action": "merged",
        "number": 7,
        "pull_request": {"id": 5, "number": 7},
        "issue": {"id": 9, "number": 3, "is_pull_request": True},
        "review": {"id": 11, "state": "approved"},
    }
    assert project_payload(None) == {}


def test_hour_file_names_are_not_zero_padded():
    # GH Archive names hours 0-23 without padding; "-03" would 404.
    assert hour_file_name(datetime(2026, 12, 2, 3, tzinfo=timezone.utc)) == "2026-12-02-3.json.gz"


def test_hours_in_window_is_inclusive():
    start = datetime(2026, 12, 1, 22, tzinfo=timezone.utc)
    end = datetime(2026, 12, 2, 1, tzinfo=timezone.utc)
    assert len(hours_in_window(start, end)) == 4
    with pytest.raises(ValueError):
        hours_in_window(end, start)
