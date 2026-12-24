from __future__ import annotations

from pathlib import Path

from ata.projects.adapters.mern import MernAdapter


def test_detects_and_profiles_fixture():
    root = Path(__file__).resolve().parents[1] / "fixtures" / "mern_app"
    adapter = MernAdapter()
    detection = adapter.detect(root)
    profile = adapter.profile(root)

    assert detection.detected is True
    assert detection.confidence >= 0.5
    assert "express" in profile.frameworks
    assert "react" in profile.frameworks
    assert "jest" in profile.test_frameworks
    assert profile.scripts["dev"] == "node src/server.js"
    # key names only; no values from .env.example
    assert profile.env_key_names == ["MONGO_URL", "JWT_SECRET", "PORT"]
