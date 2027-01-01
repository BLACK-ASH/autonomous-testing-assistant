from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .contract import AdapterMetadata, DetectionResult, ProjectProfile

_PKG_FILES = ("package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock")
_JS_TS_CONFIGS = ("tsconfig.json", "jsconfig.json")
_MERN_FRAMEWORKS = {
    "react": "react",
    "next": "nextjs",
    "express": "express",
    "koa": "koa",
    "fastify": "fastify",
    "@nestjs/core": "nestjs",
    "mongoose": "mongoose",
    "mongodb": "mongodb",
    "vite": "vite",
}
_TEST_FRAMEWORKS = {
    "jest": "jest",
    "vitest": "vitest",
    "mocha": "mocha",
    "@playwright/test": "playwright",
    "playwright": "playwright",
    "cypress": "cypress",
}
# Env files we may read for KEY NAMES ONLY. Never store values.
_ENV_NAME_FILES = (".env.example", ".env.sample", ".env.template", ".env.schema")
# If only .env exists, we still extract key names but never persist values.
_ENV_FALLBACK = (".env", ".env.local", ".env.development")


def _load_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _dep_names(pkg: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for key in ("dependencies", "devDependencies", "peerDependencies"):
        v = pkg.get(key)
        if isinstance(v, dict):
            names.update(str(k) for k in v)
    return names


def _collect_env_key_names(root: Path) -> list[str]:
    keys: list[str] = []
    seen: set[str] = set()
    candidates = [root / name for name in _ENV_NAME_FILES]
    # Only use real .env* as fallback for key-name discovery when no example exists.
    if not any(p.exists() for p in candidates):
        candidates.extend(root / name for name in _ENV_FALLBACK)
    for path in candidates:
        if not path.exists() or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export ") :].strip()
            if "=" not in line:
                continue
            name = line.split("=", 1)[0].strip()
            if not name or not name.replace("_", "").replace("-", "").isalnum():
                continue
            if name not in seen:
                seen.add(name)
                keys.append(name)
    return keys


_SHELL_META = frozenset("|&;<>$`()\n\r")


def _safe_node_start_argv(root: Path, scripts: dict[str, str]) -> list[str]:
    import shlex

    raw = scripts.get("start")
    if not raw:
        raise ValueError("package.json has no start script for managed monitoring")
    # Resolve simple `npm run <sub>` indirection statically from package.json scripts only.
    for _ in range(3):
        parts = shlex.split(raw, posix=True)
        if len(parts) == 3 and parts[0] == "npm" and parts[1] in {"run", "run-script"}:
            nxt = scripts.get(parts[2])
            if not nxt:
                raise ValueError(f"start script references missing npm script '{parts[2]}'")
            raw = nxt
        else:
            break
    try:
        tokens = shlex.split(raw, posix=True)
    except ValueError as e:
        raise ValueError(f"start script is not parseable as argv: {e}") from e
    if not tokens or tokens[0] != "node" or len(tokens) < 2:
        raise ValueError("managed monitoring requires a direct 'node <script>' start script")
    script_tok: str | None = None
    for tok in tokens[1:]:
        if not tok or any(c in _SHELL_META for c in tok) or "~" in tok or ".." in Path(tok).parts:
            raise ValueError("start script contains unsafe shell or traversal tokens")
        if tok.startswith("-"):
            if tok in {"-e", "--eval", "-p", "--print"} or not tok.startswith("--"):
                raise ValueError(f"start script node flag '{tok}' is not allowed")
            continue
        if script_tok is None:
            script_tok = tok
    if script_tok is None:
        raise ValueError("start script is missing a script file path")
    resolved = (root / script_tok).resolve()
    if not resolved.is_relative_to(root) or not resolved.is_file() or resolved.suffix not in {".js", ".mjs", ".cjs"}:
        raise ValueError("start script entry must be an existing .js/.mjs/.cjs file inside project root")
    return ["node", *tokens[1:]]


def _scripts(pkg: dict[str, Any]) -> dict[str, str]:
    raw = pkg.get("scripts")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        if isinstance(k, str) and isinstance(v, str):
            out[k] = v
    return out


class MernAdapter:
    metadata = AdapterMetadata(
        adapter_id="mern",
        name="MERN / Node.js",
        version="2.0.0",
        description="Detects and profiles MERN-style Node.js/TypeScript projects.",
        supported_runtimes=("node", "python"),
        capabilities=(
            "detect",
            "profile",
            "discover_surfaces",
            "discover_tests",
            "run_command",
            "collect_backend_signals",
            "monitor",
        ),
        runtime_bindings=(),  # core sandbox already mounts required ATA/node/python runtimes
        start_command=("npm", "run", "start"),
        signal_sources=("stdout", "stderr"),
        coverage_hook=("npm", "test", "--", "--coverage"),
    )

    @property
    def id(self) -> str:
        return self.metadata.adapter_id

    def capabilities(self) -> tuple[str, ...]:
        return self.metadata.capabilities

    def supports(self, capability: str) -> bool:
        return capability in self.metadata.capabilities

    def detect(self, root: Path) -> DetectionResult:
        reasons: list[str] = []
        score = 0.0
        pkg = _load_json(root / "package.json")
        if pkg is not None:
            score += 0.5
            reasons.append("package.json found")
            deps = _dep_names(pkg)
            matched = sorted(name for name in _MERN_FRAMEWORKS if name in deps)
            if matched:
                score += min(0.4, 0.1 * len(matched))
                reasons.append(f"framework deps: {', '.join(matched[:5])}")
            scripts = _scripts(pkg)
            if scripts:
                reasons.append("scripts found")
        for name in _JS_TS_CONFIGS:
            if (root / name).exists():
                score += 0.05
                reasons.append(f"{name} found")
                break
        for lock in ("package-lock.json", "pnpm-lock.yaml", "yarn.lock"):
            if (root / lock).exists():
                score += 0.05
                reasons.append(f"{lock} found")
                break
        detected = score >= 0.5
        if not detected:
            reasons.append("No MERN/Node.js project signals found.")
        return DetectionResult(
            adapter_id=self.id,
            detected=detected,
            confidence=min(score, 1.0),
            reasons=reasons,
            capabilities=list(self.capabilities()),
            supported=detected,
            unsupported_reason=None if detected else "Project does not look like a supported MERN/Node.js project.",
        )

    def profile(self, root: Path) -> ProjectProfile:
        pkg = _load_json(root / "package.json") or {}
        deps = _dep_names(pkg)
        frameworks = sorted({_MERN_FRAMEWORKS[d] for d in deps if d in _MERN_FRAMEWORKS})
        test_frameworks = sorted({_TEST_FRAMEWORKS[d] for d in deps if d in _TEST_FRAMEWORKS})
        scripts = _scripts(pkg)
        env_key_names = _collect_env_key_names(root)
        metadata: dict[str, Any] = {
            "package_name": pkg.get("name") if isinstance(pkg.get("name"), str) else root.name,
            "has_typescript": "typescript" in deps or (root / "tsconfig.json").exists(),
            "has_package_json": (root / "package.json").exists(),
        }
        return ProjectProfile(
            adapter_id=self.id,
            root_name=root.name,
            frameworks=frameworks,
            scripts=scripts,
            env_key_names=env_key_names,
            test_frameworks=test_frameworks,
            metadata=metadata,
        )

    # Capability methods declared in metadata. They expose adapter-owned commands/signals
    # without granting arbitrary execution.
    def discover_surfaces(self, root: Path) -> dict[str, Any]:
        from ata.analysis.source_index import index_project

        index = index_project(root)
        return {"surfaces": [s.__dict__ for s in index.surfaces]}

    def discover_tests(self, root: Path) -> dict[str, Any]:
        from ata.analysis.mern_analysis import discover_tests_for_root

        return {"test_cases": discover_tests_for_root(root, self.profile(root).test_frameworks)}

    def run_command(self, kind: str, ctx: dict[str, Any]) -> dict[str, Any]:
        scripts = self.profile(Path(ctx["root"])).scripts
        script = scripts.get(kind)
        if not script:
            raise ValueError(f"No safe script mapping for command kind '{kind}'")
        # Return an argv-style command only; execution layer validates allowlist.
        return {"kind": kind, "argv": ["npm", "run", kind], "script": script}

    def collect_backend_signals(self, ctx: dict[str, Any]) -> dict[str, Any]:
        return {"kind": "process_logs", "streams": ["stdout", "stderr"], "format": "text"}

    def monitor(self, kind: str, ctx: dict[str, Any]) -> dict[str, Any]:
        if kind != "plan":
            raise ValueError(f"Unsupported monitor plan kind '{kind}'")
        root = Path(ctx["root"]).resolve()
        start_argv = _safe_node_start_argv(root, self.profile(root).scripts)
        return {
            "adapter_id": self.id,
            "runtime_bindings": [b.as_dict() for b in self.metadata.runtime_bindings],
            "sources": {
                "source_change": self.supports("profile"),
                "backend_log": self.supports("collect_backend_signals"),
                "http_exchange": self.supports("discover_surfaces"),
                "browser": self.supports("discover_surfaces"),
            },
            "start_argv": start_argv,
        }
