"""Static JS/TS source indexing with Tree-sitter (no code execution)."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

import tree_sitter_javascript as tsjs
import tree_sitter_typescript as tsts
from tree_sitter import Language, Node, Parser

from ata.projects.paths import ensure_within_root

_JS = Language(tsjs.language())
_TS = Language(tsts.language_typescript())
_TSX = Language(tsts.language_tsx())

_PARSERS: dict[str, Parser] = {
    "javascript": Parser(_JS),
    "typescript": Parser(_TS),
    "tsx": Parser(_TSX),
}

_EXT_TO_LANG = {
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
}

_IGNORE_DIRS = {
    ".git",
    "node_modules",
    ".next",
    "dist",
    "build",
    "coverage",
    ".turbo",
    ".cache",
    "out",
    "vendor",
    ".venv",
    "venv",
}

_MAX_FILES = 2000
_MAX_FILE_BYTES = 512_000
_MAX_SYMBOLS_PER_FILE = 500


@dataclass
class IndexedFile:
    id: str
    rel_path: str
    language: str
    size_bytes: int
    sha256: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class IndexedSymbol:
    id: str
    source_file_id: str
    kind: str
    name: str
    start_line: int
    end_line: int
    signature: str = ""
    exported: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class IndexedSurface:
    id: str
    kind: str
    method: str = ""
    path: str = ""
    name: str = ""
    source_file_id: str | None = None
    symbol_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class SourceIndex:
    files: list[IndexedFile] = field(default_factory=list)
    symbols: list[IndexedSymbol] = field(default_factory=list)
    surfaces: list[IndexedSurface] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:16]}"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _node_text(node: Node, source: bytes) -> str:
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="ignore")


def _line(node: Node) -> int:
    return int(node.start_point[0]) + 1


def _end_line(node: Node) -> int:
    return int(node.end_point[0]) + 1


def iter_source_files(root: Path) -> Iterator[Path]:
    count = 0
    # Deterministic walk.
    stack = [root]
    while stack:
        current = stack.pop()
        entries = sorted(current.iterdir(), key=lambda p: p.name)
        dirs: list[Path] = []
        files: list[Path] = []
        for entry in entries:
            name = entry.name
            if entry.is_symlink():
                # Avoid symlink escapes; validate target if it exists.
                try:
                    resolved = entry.resolve(strict=True)
                    ensure_within_root(root, resolved)
                except (OSError, ValueError):
                    continue
            if entry.is_dir():
                if name not in _IGNORE_DIRS and not (name.startswith(".") and name != "."):
                    dirs.append(entry)
            elif entry.is_file():
                files.append(entry)
        stack.extend(reversed(dirs))
        for f in files:
            if f.suffix.lower() not in _EXT_TO_LANG:
                continue
            try:
                ensure_within_root(root, f.resolve(strict=True))
            except (OSError, ValueError):
                continue
            count += 1
            if count > _MAX_FILES:
                return
            yield f


def _walk(node: Node) -> Iterator[Node]:
    stack = [node]
    while stack:
        cur = stack.pop()
        yield cur
        # reverse for deterministic-ish depth-first order
        stack.extend(reversed(cur.children))


def _field(node: Node, name: str) -> Node | None:
    return node.child_by_field_name(name)


def _string_literal(node: Node, source: bytes) -> str | None:
    if node.type == "string":
        # string_fragment children hold unquoted content in these grammars
        frags = [c for c in node.children if c.type == "string_fragment"]
        if frags:
            return "".join(_node_text(f, source) for f in frags)
        raw = _node_text(node, source)
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"', "`"):
            return raw[1:-1]
        return raw
    if node.type == "template_string":
        # only capture static templates (no substitutions)
        if any(c.type == "template_substitution" for c in node.children):
            return None
        frags = [c for c in node.children if c.type in ("string_fragment", "template_chars")]
        if frags:
            return "".join(_node_text(f, source) for f in frags)
        raw = _node_text(node, source)
        return raw[1:-1] if len(raw) >= 2 else raw
    return None


def _call_name(node: Node, source: bytes) -> str | None:
    fn = _field(node, "function")
    if fn is None:
        return None
    if fn.type == "identifier":
        return _node_text(fn, source)
    if fn.type == "member_expression":
        return _node_text(fn, source)
    return _node_text(fn, source)


def _object_prop(node: Node, key: str, source: bytes) -> Node | None:
    if node.type not in ("object", "object_pattern"):
        # object literal in JS grammar is "object"
        pass
    for child in node.children:
        if child.type not in ("pair", "property"):
            continue
        k = _field(child, "key")
        v = _field(child, "value")
        if k is None or v is None:
            continue
        ktext = _node_text(k, source).strip("\"'`")
        if ktext == key:
            return v
    return None


def _is_http_method(name: str) -> bool:
    return name.lower() in {"get", "post", "put", "patch", "delete", "options", "head", "all"}


def _extract_params_signature(node: Node, source: bytes) -> str:
    params = _field(node, "parameters")
    if params is None:
        return ""
    return _node_text(params, source)


def _symbol_from_function(node: Node, source: bytes, file_id: str, kind: str, exported: bool) -> IndexedSymbol | None:
    name_node = _field(node, "name")
    name = _node_text(name_node, source) if name_node is not None else "<anonymous>"
    if not name:
        name = "<anonymous>"
    return IndexedSymbol(
        id=_new_id("sym"),
        source_file_id=file_id,
        kind=kind,
        name=name,
        start_line=_line(node),
        end_line=_end_line(node),
        signature=_extract_params_signature(node, source),
        exported=exported,
        metadata={},
    )


def _collect_symbols_and_surfaces(
    tree_root: Node, source: bytes, file: IndexedFile
) -> tuple[list[IndexedSymbol], list[IndexedSurface], list[str]]:
    symbols: list[IndexedSymbol] = []
    surfaces: list[IndexedSurface] = []
    imports: list[str] = []
    seen_symbol_keys: set[tuple[str, str, int]] = set()

    def add_symbol(sym: IndexedSymbol | None) -> None:
        if sym is None or len(symbols) >= _MAX_SYMBOLS_PER_FILE:
            return
        key = (sym.kind, sym.name, sym.start_line)
        if key in seen_symbol_keys:
            return
        seen_symbol_keys.add(key)
        symbols.append(sym)

    for node in _walk(tree_root):
        if node.type in ("import_statement", "import_clause"):
            text = _node_text(node, source)
            if "from" in text:
                # capture module specifier string literal if present
                for ch in _walk(node):
                    if ch.type == "string":
                        val = _string_literal(ch, source)
                        if val:
                            imports.append(val)
                        break
        if node.type == "call_expression":
            fn_name = _call_name(node, source)
            args = _field(node, "arguments")
            if fn_name and args:
                _maybe_route_surface(fn_name, args, source, file, surfaces)
                _maybe_react_route_surface(fn_name, args, source, file, surfaces)

        if node.type == "function_declaration":
            exported = any(c.type == "export" for c in (node.parent.children if node.parent else [])) or (
                node.parent is not None and node.parent.type in ("export_statement",)
            )
            add_symbol(_symbol_from_function(node, source, file.id, "function", exported))

        if node.type in ("class_declaration",):
            name_node = _field(node, "name")
            name = _node_text(name_node, source) if name_node else "<anonymous>"
            exported = node.parent is not None and node.parent.type == "export_statement"
            add_symbol(
                IndexedSymbol(
                    id=_new_id("sym"),
                    source_file_id=file.id,
                    kind="class",
                    name=name,
                    start_line=_line(node),
                    end_line=_end_line(node),
                    exported=exported,
                )
            )

        if node.type == "lexical_declaration" and node.parent is not None and node.parent.type in ("export_statement", "program"):
            exported = node.parent.type == "export_statement"
            for decl in node.children:
                if decl.type != "variable_declarator":
                    continue
                name_node = _field(decl, "name")
                value = _field(decl, "value")
                if name_node is None or name_node.type != "identifier" or value is None:
                    continue
                name = _node_text(name_node, source)
                if value.type in ("arrow_function", "function_expression", "function"):
                    add_symbol(
                        IndexedSymbol(
                            id=_new_id("sym"),
                            source_file_id=file.id,
                            kind="function",
                            name=name,
                            start_line=_line(decl),
                            end_line=_end_line(decl),
                            signature=_extract_params_signature(value, source),
                            exported=exported,
                            metadata={"arrow": value.type == "arrow_function"},
                        )
                    )
                elif value.type == "call_expression":
                    callee = _call_name(value, source) or ""
                    if callee in {"require", "Router", "express.Router"}:
                        add_symbol(
                            IndexedSymbol(
                                id=_new_id("sym"),
                                source_file_id=file.id,
                                kind="variable",
                                name=name,
                                start_line=_line(decl),
                                end_line=_end_line(decl),
                                exported=exported,
                                metadata={"initializer": callee},
                            )
                        )

    # Best-effort: promote obvious React component functions.
    for sym in symbols:
        if sym.kind == "function" and sym.name[:1].isupper() and file.language in ("javascript", "tsx"):
            sym.kind = "component"
    return symbols, surfaces, sorted(set(imports))


def _maybe_route_surface(fn_name: str, args: Node, source: bytes, file: IndexedFile, surfaces: list[IndexedSurface]) -> None:
    # match app.get('/x', ...), router.post("/x", ...)
    parts = fn_name.split(".")
    if len(parts) != 2:
        return
    obj, method = parts[0], parts[1].lower()
    if method not in {"get", "post", "put", "patch", "delete", "options", "head", "all", "use"}:
        return
    # heuristic: receiver names common in Express apps
    if obj.lower() not in {"app", "router", "route", "server", "api"} and not obj.lower().endswith("router"):
        return
    arg_nodes = [c for c in args.children if c.is_named]
    if not arg_nodes:
        return
    path = _string_literal(arg_nodes[0], source)
    if path is None and method == "use":
        path = "(middleware)"
    if path is None:
        return
    handler = None
    for a in reversed(arg_nodes[1:]):
        if a.type in ("identifier", "member_expression"):
            handler = _node_text(a, source)
            break
        if a.type in ("arrow_function", "function_expression", "function"):
            handler = "<inline>"
            break
    kind = "api_endpoint" if method != "use" else "middleware"
    surfaces.append(
        IndexedSurface(
            id=_new_id("srf"),
            kind=kind,
            method=method.upper() if method != "use" else "USE",
            path=path,
            name=handler or "handler",
            source_file_id=file.id,
            metadata={"framework": "express", "receiver": obj},
        )
    )


def _maybe_react_route_surface(fn_name: str, args: Node, source: bytes, file: IndexedFile, surfaces: list[IndexedSurface]) -> None:
    # Best-effort for <Route path="..." ...> represented in JSX; tree-sitter gives jsx elements, not call expressions.
    # Also detect createBrowserRouter([{path:'/x'}]) / { path: '/x', element: ... }
    base = fn_name.split(".")[-1]
    if base not in {"createBrowserRouter", "createRoutesFromElements"}:
        return
    for node in _walk(args):
        if node.type in ("pair", "property"):
            k = _field(node, "key")
            v = _field(node, "value")
            if k is None or v is None:
                continue
            key = _node_text(k, source).strip("\"'`")
            if key == "path":
                val = _string_literal(v, source)
                if val:
                    surfaces.append(
                        IndexedSurface(
                            id=_new_id("srf"),
                            kind="route",
                            method="GET",
                            path=val,
                            name="react-route",
                            source_file_id=file.id,
                            metadata={"framework": "react-router"},
                        )
                    )


def _collect_jsx_routes(tree_root: Node, source: bytes, file: IndexedFile) -> list[IndexedSurface]:
    surfaces: list[IndexedSurface] = []
    for node in _walk(tree_root):
        if node.type not in ("jsx_self_closing_element", "jsx_opening_element"):
            continue
        name_node = _field(node, "name") or (node.children[1] if len(node.children) > 1 else None)
        if name_node is None:
            continue
        tag = _node_text(name_node, source)
        if tag != "Route":
            continue
        path_val = None
        for attr in node.children:
            if attr.type != "jsx_attribute":
                continue
            # JSX grammars expose identifier/property_identifier children, not name/value fields.
            named = [c for c in attr.children if c.is_named]
            if len(named) < 2:
                continue
            an, av = named[0], named[1]
            if _node_text(an, source) != "path":
                continue
            if av.type == "string":
                path_val = _string_literal(av, source)
            else:
                for ch in _walk(av):
                    if ch.type in ("string", "template_string"):
                        path_val = _string_literal(ch, source)
                        if path_val:
                            break
            if path_val:
                break
        if path_val:
            surfaces.append(
                IndexedSurface(
                    id=_new_id("srf"),
                    kind="route",
                    method="GET",
                    path=path_val,
                    name="react-route",
                    source_file_id=file.id,
                    metadata={"framework": "react-router", "jsx": True},
                )
            )
    return surfaces


def index_project(root: Path) -> SourceIndex:
    files: list[IndexedFile] = []
    symbols: list[IndexedSymbol] = []
    surfaces: list[IndexedSurface] = []
    parse_errors = 0
    skipped_large = 0

    for path in iter_source_files(root):
        try:
            data = path.read_bytes()
        except OSError:
            parse_errors += 1
            continue
        if len(data) > _MAX_FILE_BYTES:
            skipped_large += 1
            continue
        lang = _EXT_TO_LANG[path.suffix.lower()]
        rel = path.resolve(strict=True).relative_to(root.resolve(strict=True)).as_posix()
        f = IndexedFile(
            id=_new_id("fil"),
            rel_path=rel,
            language=lang,
            size_bytes=len(data),
            sha256=_sha256(data),
            metadata={},
        )
        parser = _PARSERS[lang]
        try:
            tree = parser.parse(data)
        except ValueError:
            parse_errors += 1
            continue
        file_symbols, file_surfaces, imports = _collect_symbols_and_surfaces(tree.root_node, data, f)
        file_surfaces.extend(_collect_jsx_routes(tree.root_node, data, f))
        f.metadata["imports"] = imports[:200]
        f.metadata["symbol_count"] = len(file_symbols)
        files.append(f)
        symbols.extend(file_symbols)
        surfaces.extend(file_surfaces)

    # dedupe surfaces
    dedup: list[IndexedSurface] = []
    seen: set[tuple[str, str, str, str | None]] = set()
    for s in surfaces:
        key = (s.kind, s.method, s.path, s.source_file_id)
        if key in seen:
            continue
        seen.add(key)
        dedup.append(s)

    stats = {
        "file_count": len(files),
        "symbol_count": len(symbols),
        "surface_count": len(dedup),
        "route_count": sum(1 for s in dedup if s.kind == "route"),
        "api_endpoint_count": sum(1 for s in dedup if s.kind == "api_endpoint"),
        "parse_errors": parse_errors,
        "skipped_large_files": skipped_large,
        "max_files": _MAX_FILES,
    }
    return SourceIndex(files=files, symbols=symbols, surfaces=dedup, stats=stats)
