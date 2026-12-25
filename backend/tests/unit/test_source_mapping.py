from __future__ import annotations

from ata.correlation.source_map import map_frame_to_source, map_http_to_surface


def _snapshot() -> dict:
    return {
        "source_files": [
            {"id": "f1", "rel_path": "server/routes/users.js"},
            {"id": "f2", "rel_path": "server/routes/orders.js"},
        ],
        "symbols": [
            {"id": "s1", "source_file_id": "f1", "name": "getUser", "kind": "function", "start_line": 10, "end_line": 30},
            {"id": "s2", "source_file_id": "f2", "name": "getOrder", "kind": "function", "start_line": 1, "end_line": 20},
        ],
        "surfaces": [
            {"id": "r1", "kind": "api_endpoint", "method": "GET", "path": "/api/users/:id", "name": "getUser", "source_file_id": "f1", "symbol_id": "s1"},
        ],
        "files_by_id": {
            "f1": {"id": "f1", "rel_path": "server/routes/users.js"},
            "f2": {"id": "f2", "rel_path": "server/routes/orders.js"},
        },
        "symbols_by_id": {
            "s1": {"id": "s1", "source_file_id": "f1", "name": "getUser", "kind": "function", "start_line": 10, "end_line": 30},
            "s2": {"id": "s2", "source_file_id": "f2", "name": "getOrder", "kind": "function", "start_line": 1, "end_line": 20},
        },
    }


def test_maps_frame_to_nearest_enclosing_symbol() -> None:
    m = map_frame_to_source({"file": "/tmp/ata-workspace/server/routes/users.js", "line": 20, "function": "getUser"}, _snapshot())
    assert m["status"] == "mapped"
    assert m["file_path"] == "server/routes/users.js"
    assert m["symbol_name"] == "getUser"


def test_unresolved_frame_is_explicit() -> None:
    m = map_frame_to_source({"file": "/tmp/ata-workspace/unknown.js", "line": 1}, _snapshot())
    assert m["status"] == "unresolved"


def test_ambiguous_basename_is_explicit() -> None:
    snap = _snapshot()
    snap["source_files"] = [
        {"id": "f1", "rel_path": "a/index.js"},
        {"id": "f2", "rel_path": "b/index.js"},
    ]
    snap["symbols"] = []
    m = map_frame_to_source({"file": "index.js", "line": 1}, snap)
    assert m["status"] == "ambiguous"


def test_maps_http_to_route_handler() -> None:
    m = map_http_to_surface("GET", "/api/users/123", _snapshot())
    assert m["status"] == "mapped"
    assert m["surface_id"] == "r1"
    assert m["symbol_name"] == "getUser"
