"""Ground-truth manifest loading, integrity checks, and variant materialization.

Ground-truth labels stay outside materialized fixture variants: only evaluation
code reads the manifest, never the intelligence engine under test.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_GROUND_TRUTH = _REPO_ROOT / "backend" / "tests" / "evaluation" / "ground_truth.json"


def _canonical_tests(gt: dict[str, Any]) -> set[str]:
    return {tid for group in gt["canonical_tests"].values() for tid in group}


def load_ground_truth(path: Path = DEFAULT_GROUND_TRUTH) -> dict[str, Any]:
    """Validate the manifest up front; raise ValueError on any inconsistency."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("schema_version") != 1:
        raise ValueError("unsupported ground_truth schema_version")
    base = (_REPO_ROOT / data["base_path"]).resolve()
    if not base.is_dir():
        raise ValueError(f"missing fixture base: {base}")
    defects = data.get("defects") or []
    if len(defects) < 10:
        raise ValueError("ground truth must define at least 10 seeded defects")
    known = _canonical_tests(data)
    if not known:
        raise ValueError("ground truth has no canonical tests")
    ids: set[str] = set()
    for d in defects:
        did = d.get("id")
        if not did or did in ids or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", str(did)):
            raise ValueError(f"duplicate, empty, or unsafe defect id: {did}")
        ids.add(did)
        patch = d.get("patch") or {}
        target = (base / str(patch.get("path", ""))).resolve()
        if not target.is_relative_to(base) or not target.is_file():
            raise ValueError(f"{did}: invalid patch target {patch.get('path')}")
        old = str(patch.get("old", ""))
        new = str(patch.get("new", ""))
        if not old or old == new:
            raise ValueError(f"{did}: empty or identical patch")
        if target.read_text(encoding="utf-8").count(old) != 1:
            raise ValueError(f"{did}: patch anchor is not unique in {patch['path']}")
        plausible = d.get("plausible_locations") or []
        if not plausible or plausible[0].get("file") != d.get("file") or plausible[0].get("symbol") != d.get("symbol"):
            raise ValueError(f"{did}: primary location must be first plausible location")
        failing = d.get("expected_failing_tests") or []
        if not failing or not set(failing).issubset(known):
            raise ValueError(f"{did}: expected_failing_tests must be known canonical tests")
    data["_base_path"] = str(base)
    data["_ground_truth_path"] = str(Path(path).resolve())
    return data


def apply_patch(text: str, patch: dict[str, str]) -> str:
    old, new = patch["old"], patch["new"]
    if text.count(old) != 1:
        raise ValueError(f"patch anchor count {text.count(old)} != 1")
    return text.replace(old, new, 1)


def materialize_variant(
    defect: dict[str, Any],
    destination: Path,
    *,
    base_path: Path | str,
) -> Path:
    """Copy the clean base fixture and apply exactly one seeded defect patch."""
    base = Path(base_path).resolve()
    dest = Path(destination).resolve()
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(base, dest)
    patch = defect["patch"]
    rel = Path(patch["path"])
    if ".." in rel.parts:
        raise ValueError(f"{defect['id']}: unsafe patch path")
    target = dest / rel
    if not target.is_relative_to(dest) or not target.is_file():
        raise ValueError(f"{defect['id']}: patch target missing")
    target.write_text(apply_patch(target.read_text(encoding="utf-8"), patch), encoding="utf-8")
    verify_variant_clean(dest, defect, base)
    return dest


def verify_variant_clean(variant: Path, defect: dict[str, Any], base: Path) -> None:
    """Assert only the declared patch differs and no ground-truth labels are present."""
    base = Path(base).resolve()
    variant = Path(variant).resolve()
    base_files = sorted(p.relative_to(base) for p in base.rglob("*") if p.is_file())
    variant_files = sorted(p.relative_to(variant) for p in variant.rglob("*") if p.is_file())
    if base_files != variant_files:
        raise ValueError(f"{defect['id']}: variant file list differs from base")
    changed: list[str] = []
    for rel in base_files:
        a = (base / rel).read_bytes()
        b = (variant / rel).read_bytes()
        if a != b:
            changed.append(rel.as_posix())
    if changed != [defect["patch"]["path"]]:
        raise ValueError(f"{defect['id']}: unexpected changed files {changed}")
    leaked = [key for key in ("ground_truth", "expected_failing_tests", "plausible_locations", defect["name"])
              if key in (variant / defect["patch"]["path"]).read_text(encoding="utf-8")]
    if leaked:
        raise ValueError(f"{defect['id']}: ground-truth label leaked into variant: {leaked}")


def materialize_all(
    destination_root: Path | str,
    *,
    ground_truth: dict[str, Any] | None = None,
) -> dict[str, Path]:
    gt = ground_truth or load_ground_truth()
    root = Path(destination_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    base = Path(gt["_base_path"])
    return {
        d["id"]: materialize_variant(d, root / d["id"], base_path=base)
        for d in gt["defects"]
    }


def fixture_digest(variant: Path) -> str:
    """Deterministic digest of source content (excluding node_modules/.git)."""
    root = Path(variant).resolve()
    h = hashlib.sha256()
    for rel in sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()):
        if "node_modules" in rel.split("/") or "/.git/" in f"/{rel}":
            continue
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update((root / rel).read_bytes())
        h.update(b"\0")
    return h.hexdigest()
