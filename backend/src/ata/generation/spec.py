"""Versioned, deterministic GeneratedTestSpec model with a closed execution vocabulary.

Specs describe observable HTTP/browser steps and assertions only. They never carry
code, shell commands, external URLs or secrets, so they cannot become arbitrary
execution instructions.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

GENERATED_SPEC_VERSION = "1.0.0"
RUNNER_PROTOCOL_VERSION = "ata-runner/v0.2"

GENERATIONS = frozenset({"T0", "T1", "T2"})
KINDS = frozenset({"api_step_test", "browser_step_test"})
STEP_ACTIONS = frozenset({"http_request", "browser_open", "browser_wait"})
ASSERTION_TYPES = frozenset({
    "status_code",
    "json_path",
    "body_contains",
    "content_type_contains",
    "text_contains",
    "console_error_count",
    "page_error_count",
    "url_contains",
})
SAFE_HEADER_NAMES = frozenset({
    "accept",
    "content-type",
    "x-api-token",
    "x-legacy-token",
    "x-requested-with",
})
SAFE_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"})
SAFE_ID = re.compile(r"^[A-Za-z0-9_.:-]+$")
SAFE_PATH = re.compile(r"^/[A-Za-z0-9_./:@?&=%#-]*$")
SAFE_SELECTOR = re.compile(r"^(body|#[A-Za-z][A-Za-z0-9_-]*|\.[A-Za-z][A-Za-z0-9_-]*|[a-z][a-z0-9]*)$")
BLOCKED_PORTS = frozenset({80, 3000, 4000, 6379, 8001, 8100, 3100, 27017})
MAX_STEPS = 12
MAX_ASSERTIONS = 24
MAX_BODY_BYTES = 16_384
MAX_TIMEOUT_MS = 30_000
MAX_RESPONSE_BYTES = 65_536


class SpecValidationError(ValueError):
    """Raised when a generated spec violates the closed contract."""


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def stable_spec_id(*, generation: str, kind: str, inputs: dict[str, Any], steps: list[dict[str, Any]], assertions: list[dict[str, Any]]) -> str:
    """Stable ID from deterministic generation content only (no UUIDs, timestamps, profile IDs)."""
    payload = canonical_json({
        "version": GENERATED_SPEC_VERSION,
        "generation": generation,
        "kind": kind,
        "inputs": inputs,
        "steps": steps,
        "assertions": assertions,
    })
    return "gt_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def validate_step(step: dict[str, Any]) -> None:
    if not isinstance(step, dict) or set(step) - {"id", "action", "method", "path", "headers", "body", "raw_body", "wait_ms", "assertions"}:
        raise SpecValidationError("step has unsupported fields")
    action = step.get("action")
    if action not in STEP_ACTIONS:
        raise SpecValidationError(f"unsupported step action: {action!r}")
    if not isinstance(step.get("id"), str) or not SAFE_ID.fullmatch(step["id"]):
        raise SpecValidationError("invalid step id")
    assertions = step.get("assertions", [])
    if not isinstance(assertions, list) or len(assertions) > MAX_ASSERTIONS:
        raise SpecValidationError("invalid step assertions")
    for a in assertions:
        validate_assertion(a)
    if action == "http_request":
        method = step.get("method")
        path = step.get("path")
        if method not in SAFE_METHODS or not isinstance(path, str) or not SAFE_PATH.fullmatch(path) or ".." in path.split("/"):
            raise SpecValidationError("invalid http_request method/path")
        _validate_headers(step.get("headers", {}))
        body = step.get("body")
        raw = step.get("raw_body")
        if body is not None and raw is not None:
            raise SpecValidationError("body and raw_body are mutually exclusive")
        if body is not None and (not isinstance(body, dict) or len(canonical_json(body).encode()) > MAX_BODY_BYTES):
            raise SpecValidationError("invalid request body")
        if raw is not None and (not isinstance(raw, str) or len(raw.encode()) > MAX_BODY_BYTES):
            raise SpecValidationError("invalid raw_body")
    elif action == "browser_open":
        path = step.get("path")
        if not isinstance(path, str) or not SAFE_PATH.fullmatch(path) or ".." in path.split("/"):
            raise SpecValidationError("invalid browser_open path")
    elif action == "browser_wait":
        wait = step.get("wait_ms", 0)
        if not isinstance(wait, int) or not (0 <= wait <= 3000):
            raise SpecValidationError("invalid browser_wait")


def _validate_headers(headers: Any) -> None:
    if not isinstance(headers, dict) or len(headers) > 12:
        raise SpecValidationError("headers must be a small object")
    for name, value in headers.items():
        if not isinstance(name, str) or name.lower() not in SAFE_HEADER_NAMES:
            raise SpecValidationError(f"header {name!r} is not allowed")
        if not isinstance(value, str) or len(value) > 512 or "\n" in value or "\r" in value:
            raise SpecValidationError("invalid header value")


def validate_assertion(a: dict[str, Any]) -> None:
    if not isinstance(a, dict) or set(a) - {"type", "path", "op", "expected", "selector"}:
        raise SpecValidationError("assertion has unsupported fields")
    kind = a.get("type")
    if kind not in ASSERTION_TYPES:
        raise SpecValidationError(f"unsupported assertion type: {kind!r}")
    op = a.get("op", "eq")
    if op not in {"eq", "contains", "not_contains", "exists", "not_exists", "lte", "gte"}:
        raise SpecValidationError(f"unsupported assertion op: {op!r}")
    if "selector" in a and (not isinstance(a["selector"], str) or not SAFE_SELECTOR.fullmatch(a["selector"])):
        raise SpecValidationError("invalid assertion selector")
    if "path" in a and (not isinstance(a["path"], str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", a["path"])):
        raise SpecValidationError("invalid json_path")
    if "expected" in a and a["expected"] is not None:
        exp = a["expected"]
        if not isinstance(exp, (str, int, float, bool)) or (isinstance(exp, str) and len(exp) > 1024):
            raise SpecValidationError("invalid expected value")
        if isinstance(exp, bool) is False and isinstance(exp, int) and not (0 <= exp <= 10_000):
            raise SpecValidationError("numeric expectation out of bounds")


@dataclass
class GeneratedTestSpec:
    schema_version: str
    spec_id: str
    generation: str
    kind: str
    name: str
    target_surface: dict[str, Any]
    inputs: dict[str, Any]
    steps: list[dict[str, Any]]
    assertions: list[dict[str, Any]]
    provenance: dict[str, Any]
    validation_status: str = "candidate"
    validation_reasons: list[str] = field(default_factory=list)
    limits: dict[str, Any] = field(default_factory=lambda: {
        "timeout_ms": 15_000,
        "max_steps": MAX_STEPS,
        "max_response_bytes": MAX_RESPONSE_BYTES,
    })

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "spec_id": self.spec_id,
            "generation": self.generation,
            "kind": self.kind,
            "name": self.name,
            "target_surface": self.target_surface,
            "inputs": self.inputs,
            "steps": self.steps,
            "assertions": self.assertions,
            "provenance": self.provenance,
            "validation_status": self.validation_status,
            "validation_reasons": self.validation_reasons,
            "limits": self.limits,
        }

    @classmethod
    def create(
        cls,
        *,
        generation: str,
        kind: str,
        name: str,
        target_surface: dict[str, Any],
        inputs: dict[str, Any],
        steps: list[dict[str, Any]],
        assertions: list[dict[str, Any]],
        provenance: dict[str, Any],
        limits: dict[str, Any] | None = None,
    ) -> GeneratedTestSpec:
        if generation not in GENERATIONS or kind not in KINDS:
            raise SpecValidationError("invalid generation or kind")
        if not isinstance(name, str) or not (1 <= len(name) <= 200):
            raise SpecValidationError("invalid name")
        if not isinstance(steps, list) or not (1 <= len(steps) <= MAX_STEPS):
            raise SpecValidationError("invalid steps count")
        if not isinstance(assertions, list) or len(assertions) > MAX_ASSERTIONS:
            raise SpecValidationError("invalid assertions count")
        for step in steps:
            validate_step(step)
        for a in assertions:
            validate_assertion(a)
        all_assertions = [a for s in steps for a in s.get("assertions", [])] + assertions
        if not all_assertions:
            raise SpecValidationError("spec must declare at least one assertion")
        spec_limits = limits or {"timeout_ms": 15_000, "max_steps": MAX_STEPS, "max_response_bytes": MAX_RESPONSE_BYTES}
        if not isinstance(spec_limits.get("timeout_ms"), int) or not (100 <= spec_limits["timeout_ms"] <= MAX_TIMEOUT_MS):
            raise SpecValidationError("invalid timeout_ms")
        sid = stable_spec_id(generation=generation, kind=kind, inputs=inputs, steps=steps, assertions=assertions)
        return cls(
            schema_version=GENERATED_SPEC_VERSION,
            spec_id=sid,
            generation=generation,
            kind=kind,
            name=name,
            target_surface=target_surface,
            inputs=inputs,
            steps=steps,
            assertions=assertions,
            provenance=provenance,
            limits=spec_limits,
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GeneratedTestSpec:
        spec = cls.create(
            generation=data.get("generation", ""),
            kind=data.get("kind", ""),
            name=data.get("name", ""),
            target_surface=data.get("target_surface") or {},
            inputs=data.get("inputs") or {},
            steps=data.get("steps") or [],
            assertions=data.get("assertions") or [],
            provenance=data.get("provenance") or {},
            limits=data.get("limits"),
        )
        if data.get("schema_version") != GENERATED_SPEC_VERSION:
            raise SpecValidationError("unsupported schema_version")
        if data.get("spec_id") != spec.spec_id:
            raise SpecValidationError("spec_id is not stable/canonical")
        status = data.get("validation_status", "candidate")
        if status not in {"candidate", "validated", "rejected", "promoted"}:
            raise SpecValidationError("invalid validation_status")
        spec.validation_status = status
        spec.validation_reasons = list(data.get("validation_reasons") or [])
        return spec

    def oracle(self) -> dict[str, Any]:
        """Concrete observable expectations used by the oracle and stability gates."""
        return {
            "spec_id": self.spec_id,
            "kind": self.kind,
            "assertions": [a for s in self.steps for a in s.get("assertions", [])] + self.assertions,
            "steps": [
                {"action": s["action"], "method": s.get("method"), "path": s.get("path")}
                for s in self.steps
            ],
        }
