# Adapter Contract (Phase 7)

`ADAPTER_CONTRACT_VERSION = "1.0.0"` (`ata.projects.adapters.contract`).

## Typed contract

`ProjectAdapter` is a runtime-checkable `Protocol` with:
- `metadata: AdapterMetadata`: identity (`adapter_id`, `name`, `version`, `contract_version`, `description`), `supported_runtimes`, declared `capabilities`, `runtime_bindings`, and runtime metadata (`start_command`, `signal_sources`, `coverage_hook`).
- `id`, `capabilities()`, `supports(capability)`, `detect(root)`, `profile(root)`.

Capabilities: `detect`, `profile`, `discover_surfaces`, `discover_tests`, `run_command`, `collect_backend_signals`, `monitor` (Phase 9).

`monitor("plan", {"root": ...})` is declarative only (never spawns processes): it returns `adapter_id`, `runtime_bindings`, per-source support flags (`sources.source_change`, `sources.backend_log`, `sources.http_exchange`, `sources.browser`) and a validated direct-`node` `start_argv` derived from `package.json` `scripts.start` (resolving `npm run <sub>` indirection statically, rejecting inline eval/shell operators/path escapes). The monitoring service enforces the capability via `registry.invoke` and runs managed sessions inside verified bwrap isolation.
Supported contract versions are pinned to `1.0.0`; unknown versions are rejected at manifest load.

## Registry and manifest architecture

- Registry: `ata.projects.adapters.registry.AdapterRegistry`, facade in `ata.projects.adapters`.
- Manifests are JSON data under `backend/src/ata/projects/adapters/manifests/`. They validate identity, version, entry point, capabilities, runtime bindings, and runtime metadata.
- Entry points must match `ata.projects.adapters.<module>:<Class>`. No arbitrary import path or manifest-provided code is executed.
- Manifest loading first validates the JSON, then instantiates the trusted built-in class, then checks that the instance metadata matches the manifest. Duplicate IDs, unknown capabilities, unknown fields, and undeclared capability methods are rejected.
- Deterministic selection: sorted registry order, rank by (supported & detected, confidence + small capability bonus, adapter_id) to break ties.

## Capability negotiation

- `DetectionResult` includes `capabilities`, `supported`, and `unsupported_reason`.
- Calling an undeclared capability is rejected at registration (method present without declaration) or via `CapabilityNotSupportedError` at dispatch.
- Unsupported projects get `adapter_id="none"`, `capabilities=[]`, `supported=False`, and an actionable explanation.

## Runtime bindings and bwrap

- `RuntimeBinding(name, host_path, sandbox_path, mode="ro")` is mounted only as `--ro-bind` under `/opt/ata/runtime/<name>`.
- `verify_isolation` re-validates host paths under `<data_dir>/adapter-runtime` (no traversal, no symlink escape), checks sandbox paths under `/opt/ata/runtime/`, rejects duplicate names/targets, and probes visible runtime bindings inside bwrap.
- Any invalid binding raises `IsolationBlocked` (fail closed). All Phase 6 isolation probes remain enforced.

## Built-in adapters

- `mern` v2 (`MernAdapter`): full declared capabilities; preserves Phase 0–6 detection, profiling, surface/test discovery, and analysis behavior. Runtime metadata: start command `npm run start`, signal sources `stdout`/`stderr`, coverage hook `npm test -- --coverage`.
- `python` minimal (`PythonAdapter`): `detect` and `profile` only. Reports frameworks/test framework names; no execution support (Phase 12).
