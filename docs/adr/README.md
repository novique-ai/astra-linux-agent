# Architecture decision records

ADRs record durable architectural choices for version 0.1. Accepted records describe the current
implementation; a later change should add a new ADR that supersedes the old decision rather than
silently rewriting its rationale.

| ADR | Decision | Status |
| --- | --- | --- |
| [0001](0001-language-and-runtime.md) | Python 3.11+ and a stdlib-first runtime | Accepted |
| [0002](0002-codex-mcp-integration.md) | ChatGPT-authenticated Codex launches a stdio MCP server | Accepted |
| [0003](0003-input-backend.md) | In-tree Wayland virtual pointer and keyboard are the default input path | Accepted |
| [0004](0004-cross-tool-policy-model.md) | One consequence policy model spans every execution lane | Accepted |
| [0005](0005-browser-control.md) | Loopback CDP with a throwaway Chromium profile | Accepted |
| [0006](0006-coordinate-system.md) | Global logical coordinates are canonical | Accepted |
| [0007](0007-dependencies.md) | Standard library first; `httpx` is the sole runtime dependency | Accepted |
| [0008](0008-hyprland-ipc-and-lua.md) | Direct Hyprland sockets with classic and Lua dispatch support | Accepted |

Each ADR uses the same sections: Status, Context, Decision, Consequences, and Alternatives
considered.
