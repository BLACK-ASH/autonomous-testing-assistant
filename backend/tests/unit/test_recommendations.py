"""Rule-based test recommendation tests."""

from __future__ import annotations

from ata.execution.recommendations import recommend_tests


def _analysis() -> dict:
    return {
        "surfaces": [
            {
                "id": "srf_1",
                "kind": "api_endpoint",
                "method": "GET",
                "path": "/api/users",
                "name": "getUsers",
                "source_file_id": "fil_1",
                "metadata": {"framework": "express"},
            },
            {
                "id": "srf_2",
                "kind": "api_endpoint",
                "method": "POST",
                "path": "/api/users",
                "name": "createUser",
                "source_file_id": "fil_1",
                "metadata": {"framework": "express"},
            },
            {"id": "srf_3", "kind": "middleware", "method": "USE", "path": "/", "name": "cors"},
            {"id": "srf_4", "kind": "route", "method": "GET", "path": "/users", "name": "react-route"},
        ],
        "test_cases": [
            {
                "id": "tst_1",
                "source": "existing",
                "kind": "project_test",
                "name": "users.test.js",
                "rel_path": "tests/users.test.js",
                "framework": "jest",
                "status": "discovered",
                "metadata": {},
            }
        ],
    }


def test_recommendations_derived_from_surfaces_and_inventory_with_rationale() -> None:
    recs = recommend_tests(_analysis())
    kinds = [r["kind"] for r in recs]
    assert kinds.count("api_probe") == 2
    assert kinds.count("browser_flow") == 1
    assert kinds.count("project_test") == 1
    api = next(r for r in recs if r["target"].get("method") == "GET")
    assert api["target"]["path"] == "/api/users"
    assert "getUsers" in api["rationale"]
    assert api["surface_ids"] == ["srf_1"]
    assert api["test_id"].startswith("rec_")
    browser = next(r for r in recs if r["kind"] == "browser_flow")
    assert browser["target"]["path"] == "/users"
    assert "/users" in browser["rationale"]
    existing = next(r for r in recs if r["kind"] == "project_test")
    assert existing["target"]["rel_path"] == "tests/users.test.js"
    assert existing["test_case_ids"] == ["tst_1"]
    for r in recs:
        assert len(r["rationale"]) > 20
        assert "covers" not in r["rationale"].lower()
        assert "correct" not in r["rationale"].lower()


def test_recommendations_are_deterministic_and_deduplicated() -> None:
    a = _analysis()
    a["surfaces"].append(dict(a["surfaces"][0], id="srf_dup"))
    first = recommend_tests(a)
    second = recommend_tests(a)
    assert first == second
    assert len([r for r in first if r["kind"] == "api_probe"]) == 2
