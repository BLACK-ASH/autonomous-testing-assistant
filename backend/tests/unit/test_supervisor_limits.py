"""Resource limit enforcement inside the sandbox supervisor."""

from __future__ import annotations

import resource

from ata.execution import supervisor


def test_apply_resource_limits_sets_cpu_file_and_fd_caps(monkeypatch: object) -> None:
    calls: list[tuple[int, tuple[int, int]]] = []
    monkeypatch.setattr(resource, "setrlimit", lambda res, limits: calls.append((res, limits)))  # type: ignore[attr-defined]

    supervisor.apply_resource_limits()

    limited = {res for res, _ in calls}
    assert resource.RLIMIT_CPU in limited
    assert resource.RLIMIT_FSIZE in limited
    assert resource.RLIMIT_NOFILE in limited
    assert resource.RLIMIT_NPROC in limited
    assert all(soft > 0 and soft <= hard for _, (soft, hard) in calls)
