#!/usr/bin/env python3
"""CLI entrypoint for the Phase 5 seeded-defect evaluation bundle."""

from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO_ROOT / "backend" / "src"))

from ata.evaluation.runner import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
