"""Workspace copy safety and original-project integrity tests."""

from __future__ import annotations

from pathlib import Path

from ata.execution.workspace import cleanup_workspace, hash_tree, prepare_workspace


def test_prepare_workspace_copies_source_without_secrets_or_symlinks(tmp_path: Path) -> None:
    source = tmp_path / "project"
    (source / "src").mkdir(parents=True)
    (source / "node_modules" / "pkg").mkdir(parents=True)
    (source / ".git").mkdir()
    (source / "src" / "app.js").write_text("console.log('hi')\n")
    (source / "src" / "secret_config.pem").write_text("PRIVATE KEY")
    (source / ".env").write_text("API_KEY=topsecret123")
    (source / "node_modules" / "pkg" / "index.js").write_text("junk")
    (source / ".git" / "HEAD").write_text("ref: refs/heads/main")
    (source / "link.js").symlink_to("/etc/passwd")

    dest = tmp_path / "runs" / "exe_test" / "workspace"
    info = prepare_workspace(source, dest)

    assert (dest / "src" / "app.js").read_text() == "console.log('hi')\n"
    assert not (dest / ".env").exists()
    assert not (dest / "node_modules").exists()
    assert not (dest / ".git").exists()
    assert not (dest / "src" / "secret_config.pem").exists()
    assert not (dest / "link.js").is_symlink()
    assert not (dest / "link.js").exists()
    assert info["file_count"] == 1
    assert info["manifest"]["src/app.js"]
    assert hash_tree(source) == hash_tree(source)  # deterministic


def test_prepare_workspace_refuses_overlapping_paths(tmp_path: Path) -> None:
    source = tmp_path / "project"
    source.mkdir()
    try:
        prepare_workspace(source, source / "workspace")
        raise AssertionError("expected ValueError")
    except ValueError as e:
        assert "overlap" in str(e).lower()


def test_cleanup_workspace_removes_only_target(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    target = runs / "exe_1" / "workspace"
    target.mkdir(parents=True)
    (target / "a.txt").write_text("a")
    cleanup_workspace(target, runs)
    assert not target.exists()


def test_hash_tree_fails_closed_on_caps(tmp_path: Path) -> None:
    import pytest

    (tmp_path / "big.bin").write_bytes(b"x" * 128)
    with pytest.raises(ValueError, match="exceed"):
        hash_tree(tmp_path, max_bytes=64)
    with pytest.raises(ValueError, match="exceed"):
        hash_tree(tmp_path, max_files=0)
