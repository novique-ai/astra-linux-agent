# ADR 0001: Python language and runtime

## Status

Accepted.

## Context

The agent must implement local protocol clients, asynchronous desktop coordination, policy
evaluation, command-line tooling, and MCP transport while remaining easy to inspect and install on
Linux. Ordinary tests must run without a compositor, browser, or model service.

## Decision

Use Python 3.11 or newer. Prefer the standard library, explicit typed interfaces, async I/O at
process and socket boundaries, and small dataclasses for state contracts. Keep compositor,
capture, input, browser, policy, and MCP concerns behind separate modules.

The executable entry point is `astra-agent`. Long-running desktop waits use events or bounded
predicate polling rather than fixed sleeps. Live desktop, browser, and Codex tests remain opt-in.

## Consequences

- The package can use `tomllib`, `asyncio.timeout`, modern typing, and dataclass slots.
- Protocol implementations are reviewable in-tree and do not inherit large framework lifecycles.
- Blocking Wayland calls run in worker threads where they meet async router code.
- Contributors must maintain ruff and mypy compatibility across supported Python versions.
- Python protocol code is larger than a wrapper around generated native bindings.

## Alternatives considered

- **Rust:** strong protocol and safety tooling, but a larger build and packaging surface for the
  initial capability layer.
- **Go:** simple deployment, but less aligned with the existing typed Python policy and tool model.
- **JavaScript or TypeScript:** strong browser tooling, but would add a second runtime and encourage
  framework dependencies not needed by the desktop protocols.
