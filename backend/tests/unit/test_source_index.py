from __future__ import annotations

from pathlib import Path

from ata.analysis.source_index import index_project


def test_indexes_routes_symbols_and_react_routes():
    root = Path(__file__).resolve().parents[1] / "fixtures" / "mern_app"
    index = index_project(root)

    rels = {f.rel_path for f in index.files}
    assert "src/server.js" in rels
    assert "src/routes/users.js" in rels
    assert "src/components/App.tsx" in rels

    symbol_names = {(s.kind, s.name) for s in index.symbols}
    assert ("function", "listUsers") in symbol_names
    assert ("function", "createUser") in symbol_names

    surfaces = {(s.kind, s.method, s.path) for s in index.surfaces}
    assert ("api_endpoint", "GET", "/health") in surfaces
    assert ("api_endpoint", "GET", "/") in surfaces
    assert ("api_endpoint", "POST", "/") in surfaces
    assert ("middleware", "USE", "/api/users") in surfaces
    assert ("route", "GET", "/") in surfaces
    assert ("route", "GET", "/login") in surfaces

    assert index.stats["file_count"] >= 4
    assert index.stats["parse_errors"] == 0
