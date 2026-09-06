# ADR 0007: Dependency policy

## Status

Accepted.

## Context

This project sits on a sensitive local execution boundary. Each dependency increases installation,
supply-chain, API-stability, and transitive review cost. Most required protocols are small enough
to implement with Python's socket, asyncio, JSON, struct, zlib, and TOML support.

The semantic browser lane needs a maintained asynchronous HTTP implementation for Chromium's local
discovery endpoints.

## Decision

Use the Python standard library by default. Permit `httpx` as the only effective third-party
runtime dependency, limited to loopback CDP HTTP discovery with environment proxy inheritance
disabled.

Keep Wayland wire handling, Hyprland IPC, MCP and JSON-RPC, CDP message multiplexing, WebSocket,
and the PNG decoder in-tree. External executables such as `grim`, clipboard helpers, browsers, Git,
systemd, and container engines are capabilities discovered at runtime, not Python dependencies.

Limit development dependencies to pytest and its async/coverage helpers, ruff, and mypy. Python
3.11 is the minimum, so the conditional `tomli` compatibility marker does not install on supported
runtimes.

## Consequences

- Runtime installation has a small transitive package surface.
- Security-sensitive protocol behavior is directly reviewable in the repository.
- Maintainers own correctness and compatibility for the in-tree protocol subsets.
- New features must justify any proposed dependency through a new or superseding ADR.
- Browser-disabled deployments still install `httpx`; optional packaging is not used in 0.1.

## Alternatives considered

- **Generated Wayland bindings:** rejected because the required interface subset is small and the
  dependency would dominate the input layer.
- **MCP framework:** rejected because the server needs a narrow tools-and-elicitation subset.
- **Playwright or Selenium:** rejected because browser control needs only direct CDP.
- **A WebSocket package:** rejected because the required RFC 6455 client subset is implemented
  locally and tested.
- **No third-party runtime dependencies:** rejected because maintaining HTTP semantics is not core
  to the project and `httpx` provides a bounded, mature implementation.
