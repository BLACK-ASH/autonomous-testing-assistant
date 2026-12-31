"""Three deterministic generation strategies: T0 surfaces, T1 contracts, T2 source-informed.

All facts come from the Phase 7 analysis snapshot and read-only inspection of
indexed project source files. No ground truth, LLM, generated code or shell.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ata.analysis.source_index import iter_source_files
from ata.generation.spec import GeneratedTestSpec

MAX_SOURCE_BYTES = 256 * 1024
MAX_SOURCE_FILES = 300
MAX_HANDLER_LINES = 160
UNKNOWN_ID = "999999"
SYNTHETIC_AUTH = "synthetic-local-check"


@dataclass
class HandlerFacts:
    statuses: set[int] = field(default_factory=set)
    required_fields: list[str] = field(default_factory=list)
    optional_fields: list[str] = field(default_factory=list)
    required_operator: str = ""
    response_key: str = ""
    auth_header: str = ""
    auth_status: int | None = None
    query_param: str = ""
    query_field: str = ""
    id_field: str = ""


@dataclass
class SourceFacts:
    handlers: dict[str, HandlerFacts] = field(default_factory=dict)
    seeds: dict[str, list[dict[str, str]]] = field(default_factory=dict)
    client_fetches: list[str] = field(default_factory=list)
    client_roots: list[str] = field(default_factory=list)
    client_render_fields: dict[str, str] = field(default_factory=dict)

    def seed_items(self, collection: str) -> list[dict[str, str]]:
        singular = collection.rstrip("s")
        for key in (singular.upper() + "S", singular.upper(), collection.upper()):
            if key in self.seeds:
                return self.seeds[key]
        for key, items in self.seeds.items():
            if key.lower().startswith(singular[:3].lower()):
                return items
        return []


def _read_indexed_sources(root: Path, analysis: dict[str, Any]) -> dict[str, str]:
    """Read only files present in the analysis index, using the safe source walker."""
    indexed = {str(f.get("rel_path", "")) for f in (analysis.get("source_files") or []) if f.get("rel_path")}
    out: dict[str, str] = {}
    for path in iter_source_files(root):
        rel = path.relative_to(root).as_posix()
        if rel not in indexed or len(out) >= MAX_SOURCE_FILES:
            continue
        try:
            size = path.stat().st_size
            if size > MAX_SOURCE_BYTES:
                continue
            out[rel] = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
    return out


def _handler_slice(source: str, start_line: int, end_line: int) -> str:
    lines = source.splitlines()
    start = max(0, start_line - 1)
    end = min(len(lines), max(start + 1, end_line), start + MAX_HANDLER_LINES)
    return "\n".join(lines[start:end])


def _extract_handler_facts(code: str) -> HandlerFacts:
    facts = HandlerFacts()
    for status in re.findall(r"res\.json\(\s*(\d{3})\b", code):
        facts.statuses.add(int(status))
    required = re.search(r"if\s*\(\s*(!?(?:req\.)?body\.\w+(?:\s*(?:\|\||&&)\s*!?(?:req\.)?body\.\w+)*)\s*\)[^{]*res\.json\(\s*(\d{3})", code)
    if required:
        cond, status = required.group(1), int(required.group(2))
        facts.required_operator = "||" if "||" in cond else "single"
        facts.required_fields = list(dict.fromkeys(re.findall(r"!?(?:req\.)?body\.([A-Za-z_]\w*)", cond)))
        if status == 400:
            facts.statuses.add(400)
    facts.optional_fields = [
        f for f in dict.fromkeys(re.findall(r"(?:req\.)?body\.([A-Za-z_]\w*)", code))
        if f not in facts.required_fields
    ]
    for status, key in re.findall(r"res\.json\(\s*(\d{3})\s*,\s*\{\s*([A-Za-z_]\w*)\s*[,:}]", code):
        facts.statuses.add(int(status))
        if key != "error" and (not facts.response_key or int(status) in (200, 201)):
            facts.response_key = key
    header = re.search(r'req\.headers\[\s*["\']([a-z0-9-]+)["\']\s*\]', code)
    if header:
        facts.auth_header = header.group(1)
        block_status = re.search(rf"req\.headers\[\s*['\"]{re.escape(header.group(1))}['\"]\s*\]\s*\)\s*return\s*res\.json\(\s*(\d{{3}})", code)
        facts.auth_status = int(block_status.group(1)) if block_status else 403
    query = re.search(r'searchParams\.get\(\s*["\']([A-Za-z_]\w*)["\']\s*\)', code)
    if query:
        facts.query_param = query.group(1)
        cmp = re.search(r"\.(\w+)\s*===\s*" + re.escape(facts.query_param), code)
        facts.query_field = cmp.group(1) if cmp else facts.query_param
    return facts


def _extract_seeds(sources: dict[str, str]) -> dict[str, list[dict[str, str]]]:
    seeds: dict[str, list[dict[str, str]]] = {}
    for code in sources.values():
        for name, body in re.findall(r"const\s+([A-Z][A-Z0-9_]*)\s*=\s*\[([^\]]{0,2048})\]", code, re.DOTALL):
            for obj in re.findall(r"\{([^{}]+)\}", body):
                item = dict(re.findall(r'([A-Za-z_]\w*)\s*:\s*"([^"]*)"', obj))
                if item.get("id"):
                    seeds.setdefault(name, []).append(item)
    return seeds


def _collect_source_facts(root: Path, analysis: dict[str, Any]) -> SourceFacts:
    sources = _read_indexed_sources(root, analysis)
    facts = SourceFacts(seeds=_extract_seeds(sources))
    files = {str(f["id"]): str(f.get("rel_path", "")) for f in (analysis.get("source_files") or [])}
    symbols = list(analysis.get("symbols") or [])
    for surface in analysis.get("surfaces") or []:
        if surface.get("kind") != "api_endpoint":
            continue
        name = str(surface.get("name") or "")
        rel = files.get(str(surface.get("source_file_id") or ""), "")
        code = sources.get(rel, "")
        if not name or name == "<inline>" or not code:
            continue
        sym = next((s for s in symbols if s.get("name") == name and files.get(str(s.get("source_file_id"))) == rel), None)
        if sym is None:
            continue
        snippet = _handler_slice(code, int(sym.get("start_line", 1)), int(sym.get("end_line", 1)))
        hf = _extract_handler_facts(snippet)
        hf.id_field = "id"
        facts.handlers[name] = hf
    for rel, code in sources.items():
        if "client-app" in rel or "public/" in rel:
            facts.client_fetches.extend(re.findall(r'fetch\(\s*["\'](/[^"\']+)["\']', code))
            facts.client_roots.extend(re.findall(r'getElementById\(\s*["\']([A-Za-z][\w-]*)["\']\s*\)', code))
            for fn, rendered in re.findall(r"function\s+(render\w+)\s*\([^)]*\)\s*\{[^}]*?map\(\([^)]*\)\s*=>\s*\w+\.(\w+)", code, re.DOTALL):
                facts.client_render_fields[fn.lower()] = rendered
    return facts


def _surface_meta(surface: dict[str, Any], files: dict[str, str], adapter_id: str, contract_version: str, profile_id: str | None) -> tuple[dict[str, Any], dict[str, Any]]:
    rel = files.get(str(surface.get("source_file_id") or ""), "")
    target_surface = {
        "surface_id": surface.get("id"),
        "kind": surface.get("kind"),
        "method": surface.get("method") or "",
        "path": surface.get("path") or "",
        "name": surface.get("name") or "",
        "source_file": rel,
        "symbol_id": surface.get("symbol_id"),
    }
    provenance = {
        "adapter_id": adapter_id,
        "adapter_contract_version": contract_version,
        "profile_id": profile_id,
        "surface_id": surface.get("id"),
        "symbol_id": surface.get("symbol_id"),
        "source_file": rel,
        "source_name": surface.get("name") or "",
        "derived_from": ["analysis.surfaces"],
    }
    return target_surface, provenance


def _http_step(step_id: str, method: str, path: str, *, headers: dict[str, str] | None = None, body: dict[str, Any] | None = None, raw_body: str | None = None, assertions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    step: dict[str, Any] = {"id": step_id, "action": "http_request", "method": method, "path": path, "assertions": assertions or []}
    if headers:
        step["headers"] = headers
    if body is not None:
        step["body"] = body
    if raw_body is not None:
        step["raw_body"] = raw_body
    return step


def _status(expected: int) -> dict[str, Any]:
    return {"type": "status_code", "op": "eq", "expected": expected}


def _json(path: str, expected: Any, op: str = "eq") -> dict[str, Any]:
    return {"type": "json_path", "path": path, "op": op, "expected": expected}


def _spec(
    *,
    generation: str,
    kind: str,
    name: str,
    surface: dict[str, Any],
    files: dict[str, str],
    adapter_id: str,
    contract_version: str,
    profile_id: str | None,
    inputs: dict[str, Any],
    steps: list[dict[str, Any]],
    assertions: list[dict[str, Any]],
    derived_from: list[str],
) -> GeneratedTestSpec:
    target, prov = _surface_meta(surface, files, adapter_id, contract_version, profile_id)
    prov["strategy"] = generation
    prov["derived_from"] = derived_from
    return GeneratedTestSpec.create(
        generation=generation,
        kind=kind,
        name=name,
        target_surface=target,
        inputs=inputs,
        steps=steps,
        assertions=assertions,
        provenance=prov,
    )


def _concrete_surfaces(analysis: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for s in analysis.get("surfaces") or []:
        if s.get("kind") != "api_endpoint":
            continue
        method = str(s.get("method") or "").upper()
        path = str(s.get("path") or "")
        if method in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"} and path.startswith("/"):
            out.append({**s, "method": method, "path": path})
    return sorted(out, key=lambda s: (s["path"], s["method"]))


def _t0(analysis: dict[str, Any], files: dict[str, str], ctx: dict[str, Any]) -> list[GeneratedTestSpec]:
    specs: list[GeneratedTestSpec] = []
    for s in _concrete_surfaces(analysis):
        path = s["path"]
        if s["method"] != "GET" or ":" in path:
            continue
        inputs = {"method": "GET", "path": path}
        steps = [_http_step("step_1", "GET", path, assertions=[
            _status(200),
            {"type": "content_type_contains", "op": "contains", "expected": "json"},
        ])]
        specs.append(_spec(
            generation="T0", kind="api_step_test", name=f"T0 surface GET {path}", surface=s,
            files=files, inputs=inputs, steps=steps, assertions=[], derived_from=["analysis.surfaces"], **ctx,
        ))
    return specs


def _t1(analysis: dict[str, Any], files: dict[str, str], ctx: dict[str, Any]) -> list[GeneratedTestSpec]:
    specs: list[GeneratedTestSpec] = []
    seen: set[str] = set()

    def add(spec: GeneratedTestSpec) -> None:
        if spec.spec_id not in seen:
            seen.add(spec.spec_id)
            specs.append(spec)

    routes = sorted({str(s.get("path") or "") for s in (analysis.get("surfaces") or []) if s.get("kind") == "route" and str(s.get("path") or "").startswith("/")})
    for path in routes:
        # SPA client routes are served via the app root with a hash fragment, not by the static server.
        open_path = "/" if path == "/" else f"/#{path}"
        steps = [
            {"id": "step_1", "action": "browser_open", "path": open_path, "assertions": []},
            {"id": "step_2", "action": "browser_wait", "wait_ms": 300, "assertions": []},
        ]
        assertions = [
            {"type": "page_error_count", "op": "eq", "expected": 0},
            {"type": "console_error_count", "op": "eq", "expected": 0},
        ]
        add(_spec(
            generation="T1", kind="browser_step_test", name=f"T1 browser route {path}",
            surface={"kind": "route", "path": path, "name": ""}, files=files,
            inputs={"url_path": open_path}, steps=steps, assertions=assertions,
            derived_from=["analysis.surfaces.route"], **ctx,
        ))

    for s in _concrete_surfaces(analysis):
        method, path = s["method"], s["path"]
        if ":" in path:
            concrete = re.sub(r"/:[A-Za-z_]\w*", f"/{UNKNOWN_ID}", path)
            if method == "GET":
                inputs = {"method": "GET", "path": concrete, "case": "unknown_id"}
                steps = [_http_step("step_1", "GET", concrete, assertions=[_status(404)])]
                add(_spec(generation="T1", kind="api_step_test", name=f"T1 GET unknown {path}", surface=s,
                          files=files, inputs=inputs, steps=steps, assertions=[],
                          derived_from=["contract.rest_unknown_id"], **ctx))
            elif method == "DELETE":
                headers = {"x-api-token": SYNTHETIC_AUTH, "x-legacy-token": SYNTHETIC_AUTH}
                inputs = {"method": "DELETE", "path": concrete, "case": "unknown_id"}
                steps = [_http_step("step_1", "DELETE", concrete, headers=headers, assertions=[_status(404)])]
                add(_spec(generation="T1", kind="api_step_test", name=f"T1 DELETE unknown {path}", surface=s,
                          files=files, inputs=inputs, steps=steps, assertions=[],
                          derived_from=["contract.rest_unknown_id"], **ctx))
            elif method == "PUT":
                sample = {"name": "Contract Probes"}
                inputs = {"method": "PUT", "path": concrete, "case": "update_missing_body_fields", "body": sample}
                steps = [_http_step("step_1", "PUT", concrete, body=sample, assertions=[_status(404)])]
                add(_spec(generation="T1", kind="api_step_test", name=f"T1 PUT update {path}", surface=s,
                          files=files, inputs=inputs, steps=steps, assertions=[],
                          derived_from=["contract.rest_unknown_id"], **ctx))
        elif method == "POST":
            inputs = {"method": "POST", "path": path, "case": "empty_body"}
            steps = [_http_step("step_1", "POST", path, body={}, assertions=[_status(400)])]
            add(_spec(generation="T1", kind="api_step_test", name=f"T1 POST empty {path}", surface=s,
                      files=files, inputs=inputs, steps=steps, assertions=[],
                      derived_from=["contract.rest_validation"], **ctx))
            malformed = {"method": "POST", "path": path, "case": "malformed_json"}
            msteps = [_http_step("step_1", "POST", path, headers={"content-type": "application/json"},
                                 raw_body="{invalid-json", assertions=[_status(400)])]
            add(_spec(generation="T1", kind="api_step_test", name=f"T1 POST malformed JSON {path}", surface=s,
                      files=files, inputs=malformed, steps=msteps, assertions=[],
                      derived_from=["contract.json_syntax"], **ctx))
    return specs


def _t2(analysis: dict[str, Any], files: dict[str, str], ctx: dict[str, Any], facts: SourceFacts) -> list[GeneratedTestSpec]:
    specs: list[GeneratedTestSpec] = []
    seen: set[str] = set()

    def add(spec: GeneratedTestSpec) -> None:
        if spec.spec_id not in seen:
            seen.add(spec.spec_id)
            specs.append(spec)

    for s in _concrete_surfaces(analysis):
        method, path, handler = s["method"], s["path"], str(s.get("name") or "")
        hf = facts.handlers.get(handler)
        if hf is None:
            continue
        prov_extra = ["analysis.symbols", "source.handler"]

        # Concrete random-ID lookup assertions derived from handler seed arrays.
        if ":" in path:
            collection = path.split("/")[2] if len(path.split("/")) > 2 else ""
            seeds = facts.seed_items(collection)
            if seeds and method == "GET":
                item = seeds[0]
                concrete = re.sub(r"/:[A-Za-z_]\w*", f"/{item['id']}", path)
                expected_status = next((c for c in (200, 201) if c in hf.statuses), 200)
                assertions = [_status(expected_status)]
                if hf.response_key and hf.id_field in item:
                    assertions.append(_json(f"{hf.response_key}.{hf.id_field}", item[hf.id_field]))
                inputs = {"method": "GET", "path": concrete, "seed_id": item["id"]}
                steps = [_http_step("step_1", "GET", concrete, assertions=assertions)]
                add(_spec(generation="T2", kind="api_step_test", name=f"T2 GET {path} seeded id", surface=s,
                          files=files, inputs=inputs, steps=steps, assertions=[],
                          derived_from=prov_extra + ["source.seeds"], **ctx))
            if seeds and method == "PUT":
                item = seeds[0]
                concrete = re.sub(r"/:[A-Za-z_]\w*", f"/{item['id']}", path)
                field = hf.required_fields[0] if hf.required_fields else "name"
                value = f"Updated {field}"
                assertions = [_status(200)]
                if hf.response_key:
                    assertions.append(_json(f"{hf.response_key}.{field}", value))
                body = {field: value}
                inputs = {"method": "PUT", "path": concrete, "body": body}
                steps = [_http_step("step_1", "PUT", concrete, body=body, assertions=assertions)]
                add(_spec(generation="T2", kind="api_step_test", name=f"T2 PUT {path} update field", surface=s,
                          files=files, inputs=inputs, steps=steps, assertions=[],
                          derived_from=prov_extra + ["source.seeds"], **ctx))
            if seeds and method == "DELETE":
                item = seeds[0]
                concrete = re.sub(r"/:[A-Za-z_]\w*", f"/{item['id']}", path)
                if hf.auth_header and hf.auth_status:
                    no_auth = {"method": "DELETE", "path": concrete, "case": "missing_auth"}
                    steps = [_http_step("step_1", "DELETE", concrete, assertions=[_status(hf.auth_status)])]
                    add(_spec(generation="T2", kind="api_step_test", name=f"T2 DELETE {path} without {hf.auth_header}", surface=s,
                              files=files, inputs=no_auth, steps=steps, assertions=[],
                              derived_from=prov_extra + ["source.auth_header", "source.seeds"], **ctx))
                    with_auth = {"method": "DELETE", "path": concrete, "case": "with_auth", "header": hf.auth_header}
                    headers = {hf.auth_header: SYNTHETIC_AUTH}
                    asteps = [_http_step("step_1", "DELETE", concrete, headers=headers, assertions=[
                        _status(200),
                        {"type": "json_path", "path": "deleted", "op": "eq", "expected": item["id"]},
                    ])]
                    add(_spec(generation="T2", kind="api_step_test", name=f"T2 DELETE {path} with {hf.auth_header}", surface=s,
                              files=files, inputs=with_auth, steps=asteps, assertions=[],
                              derived_from=prov_extra + ["source.auth_header", "source.seeds"], **ctx))
                else:
                    inputs = {"method": "DELETE", "path": concrete, "case": "delete_existing"}
                    steps = [_http_step("step_1", "DELETE", concrete, assertions=[
                        _status(200),
                        {"type": "json_path", "path": "deleted", "op": "eq", "expected": item["id"]},
                    ])]
                    add(_spec(generation="T2", kind="api_step_test", name=f"T2 DELETE {path} seeded id", surface=s,
                              files=files, inputs=inputs, steps=steps, assertions=[],
                              derived_from=prov_extra + ["source.seeds"], **ctx))

        elif method == "POST" and hf.required_fields:
            collection = path.rstrip("/").split("/")[-1]
            seeds = facts.seed_items(collection)
            complete = {f: f"Generated {f}" for f in hf.required_fields}
            created_key = hf.response_key or (collection.rstrip("s") if len(collection) > 1 else "item")
            positive_inputs = {"method": "POST", "path": path, "case": "valid_body", "body": complete}
            positive_assertions = [_status(201)]
            if hf.required_fields:
                positive_assertions.append(_json(f"{created_key}.{hf.required_fields[0]}", complete[hf.required_fields[0]]))
            positive_steps = [_http_step("step_1", "POST", path, body=complete, assertions=positive_assertions)]
            add(_spec(generation="T2", kind="api_step_test", name=f"T2 POST {path} valid required fields", surface=s,
                      files=files, inputs=positive_inputs, steps=positive_steps, assertions=[],
                      derived_from=prov_extra + ["source.required_fields"], **ctx))

            # Required-field rejection: omit one required field, or send only optional fields.
            if len(hf.required_fields) >= 2 and hf.required_operator == "||":
                partial = dict(complete)
                missing = hf.required_fields[-1]
                partial.pop(missing)
                inputs = {"method": "POST", "path": path, "case": "missing_required_field", "body": partial}
                steps = [_http_step("step_1", "POST", path, body=partial, assertions=[_status(400)])]
                add(_spec(generation="T2", kind="api_step_test", name=f"T2 POST {path} missing {missing}", surface=s,
                          files=files, inputs=inputs, steps=steps, assertions=[],
                          derived_from=prov_extra + ["source.required_fields"], **ctx))
            elif hf.required_fields and hf.optional_fields:
                optional = hf.optional_fields[0]
                sample_value = next((item.get(optional) for item in seeds if item.get(optional)), "synthetic")
                partial = {optional: sample_value}
                inputs = {"method": "POST", "path": path, "case": "only_optional_field", "body": partial}
                steps = [_http_step("step_1", "POST", path, body=partial, assertions=[_status(400)])]
                add(_spec(generation="T2", kind="api_step_test", name=f"T2 POST {path} missing {hf.required_fields[0]}", surface=s,
                          files=files, inputs=inputs, steps=steps, assertions=[],
                          derived_from=prov_extra + ["source.required_fields", "source.seeds"], **ctx))

        elif method == "GET" and hf.query_param and hf.query_field:
            collection = path.rstrip("/").split("/")[-1]
            seeds = facts.seed_items(collection)
            values = list(dict.fromkeys(item.get(hf.query_field) for item in seeds if item.get(hf.query_field)))
            value = values[-1] if values else ""
            if value:
                qpath = f"{path}?{hf.query_param}={value}"
                array_key = hf.response_key or collection
                assertions = [_status(200), _json(f"{array_key}.0.{hf.query_field}", value)]
                inputs = {"method": "GET", "path": qpath, "query": {hf.query_param: value}}
                steps = [_http_step("step_1", "GET", qpath, assertions=assertions)]
                add(_spec(generation="T2", kind="api_step_test", name=f"T2 GET {path} filter {hf.query_param}", surface=s,
                          files=files, inputs=inputs, steps=steps, assertions=[],
                          derived_from=prov_extra + ["source.query_param", "source.seeds"], **ctx))

    # Source-informed browser specs tying client fetch paths to rendered DOM roots and server seeds.
    routes = [str(s.get("path") or "") for s in (analysis.get("surfaces") or []) if s.get("kind") == "route"]
    for fetch_path in sorted(set(facts.client_fetches)):
        collection = fetch_path.rstrip("/").split("/")[-1]
        seeds = facts.seed_items(collection)
        if not seeds:
            continue
        root_id = next((r for r in facts.client_roots if r.lower() == collection or r.lower().startswith(collection[:3])), "")
        if not root_id:
            continue
        render_fn = "render" + collection.capitalize()
        field = facts.client_render_fields.get(render_fn.lower(), "name" if "name" in seeds[0] else "title")
        expected = seeds[0].get(field, "")
        if not expected:
            continue
        route_path = next((r for r in routes if collection in r), "/")
        open_path = "/" if route_path == "/" else f"/#{route_path}"
        steps = [
            {"id": "step_1", "action": "browser_open", "path": open_path, "assertions": []},
            {"id": "step_2", "action": "browser_wait", "wait_ms": 350, "assertions": []},
        ]
        assertions = [
            {"type": "text_contains", "selector": f"#{root_id}", "op": "contains", "expected": expected},
            {"type": "page_error_count", "op": "eq", "expected": 0},
            {"type": "console_error_count", "op": "eq", "expected": 0},
        ]
        add(_spec(generation="T2", kind="browser_step_test", name=f"T2 browser {route_path} renders {collection}",
                  surface={"kind": "route", "path": route_path, "name": render_fn, "method": "GET"},
                  files=files, inputs={"url_path": open_path, "selector": f"#{root_id}", "expected": expected},
                  steps=steps, assertions=assertions,
                  derived_from=["source.client_fetch", "source.dom_roots", "source.seeds"], **ctx))
    return specs


def generate_specs(
    analysis: dict[str, Any],
    root: Path,
    *,
    adapter_id: str,
    contract_version: str,
    profile_id: str | None = None,
) -> list[GeneratedTestSpec]:
    """Generate specs from T0, T1 and T2. Deterministic for a given analysis + source snapshot."""
    ctx = {"adapter_id": adapter_id, "contract_version": contract_version, "profile_id": profile_id}
    files = {str(f["id"]): str(f.get("rel_path", "")) for f in (analysis.get("source_files") or [])}
    facts = _collect_source_facts(root, analysis)
    specs: list[GeneratedTestSpec] = []
    for fn in (_t0, _t1):
        specs.extend(fn(analysis, files, ctx))
    specs.extend(_t2(analysis, files, ctx, facts))
    unique: dict[str, GeneratedTestSpec] = {}
    for spec in specs:
        # Duplicate gate: identical canonical spec_id collapses to one spec.
        unique.setdefault(spec.spec_id, spec)
    return sorted(unique.values(), key=lambda s: (s.generation, s.kind, s.name, s.spec_id))
