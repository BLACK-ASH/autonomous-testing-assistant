from __future__ import annotations

from pathlib import Path

from ata.localization.service import read_source_snippet


def test_source_snippet_redacts_secrets_and_bounds_lines(tmp_path: Path) -> None:
    rel = Path("server") / "routes" / "users.js"
    target = tmp_path / rel
    target.parent.mkdir(parents=True)
    target.write_text("\n".join(f"const l{i} = 1;" for i in range(1, 30)) + "\nconst token = 'supersecret123';\n", encoding="utf-8")

    snippet = read_source_snippet(tmp_path, str(rel), 30, 30)
    assert "lines" in snippet
    assert "supersecret123" not in str(snippet)
    assert "[REDACTED]" in str(snippet)
    assert len(snippet["lines"]) <= 9


def test_source_snippet_rejects_traversal(tmp_path: Path) -> None:
    assert read_source_snippet(tmp_path, "../../etc/passwd", 1, 1)["error"] == "unsafe_path"
