# Architecture

## Purpose and boundary

astra-linux-agent is a Linux computer-use capability layer for GPT-6 Astra running through
Codex with ChatGPT subscription authentication, initially targeting Wayland/Hyprland.

It is not an OpenAI API client. It contains no API-key path and does not use API billing.
Codex authenticates through its supported **Sign in with ChatGPT** flow and launches the agent
through its supported MCP extension mechanism. The project does not proxy, spoof, scrape, or
circumvent ChatGPT authentication. It is an independent project and is not affiliated with or
endorsed by OpenAI.

Version 0.1 targets Hyprland 0.56.2. KDE, GNOME, and X11 backends are not implemented.

## Process topology

```text
GPT-6 Astra
    |
    v
Codex CLI (ChatGPT authentication)
    |  stdio MCP / JSON-RPC
    v
astra-agent mcp
    |
    +-- policy engine and scope guard
    |       +-- grants and confirmation
    |       +-- kill switch and human takeover
    |       `-- redacted JSONL audit
    |
    +-- capability router
            +-- observation: grim + Hyprland state
            +-- desktop: Hyprland IPC
            +-- input: in-tree Wayland client
            +-- browser: loopback CDP
            `-- structured Linux tools
```

Codex starts `astra-agent mcp` as a child process. Standard input and output carry MCP; logs use
standard error. The server exposes screenshots as MCP image content blocks, desktop state as text,
and optionally `structuredContent`.

## Layers

### MCP transport and provider

`mcp/` implements newline-delimited JSON-RPC and the MCP initialize, tool-list, tool-call,
cancellation, and elicitation paths. `router/mcp_bridge.py` defines the model-facing tool schemas
and translates router results into text, image, and optional structured content.

`structuredContent` is disabled by default. Older Codex builds could drop the `content` array when
it was present (openai/codex#10334), which would remove screenshots. Text plus image remains the
compatibility path.

### Capability router

The router is the single execution coordinator. It checks session lock, stage scope, policy,
grants, confirmation, and emergency state before invoking a backend. Visual and structured routes
produce the same normalized policy intents. Successful computer actions can return a fresh
screenshot and current desktop state.

The normal action sequence is:

1. Observe current focus, outputs, workspaces, windows, cursor, and lock state.
2. Resolve the action target and stage scope.
3. Normalize the request to an intent and authorize it.
4. Execute on exactly one capability lane.
5. Wait for compositor quiet or visual stability within a timeout.
6. Return the result and, by default, a new screenshot.

### Desktop model and Hyprland backend

`desktop/model.py` is the compositor-neutral state boundary. The Hyprland backend reads JSON from
the request socket using the `j/` prefix and subscribes persistently to the event socket. Operations
that expect an event establish the watch before acting so a fast event cannot be missed.

On the Hyprland 0.56.2 target, public window handles derive from `stableId` as `win-<hex>`.
Compositor addresses remain backend-internal and are never included in model state.

### Observation and coordinates

`grim` captures a monitor, window region, arbitrary region, or the desktop bounds. Captures and
Hyprland geometry use global logical coordinates. The frame records its logical source rectangle,
capture scale, transmit scale, and output transform.

`desktop/coordinates/` is the only coordinate-arithmetic module. Model coordinates follow this
chain:

```text
transmitted pixels / transmit_scale
    -> captured-image pixels / capture_scale
    -> logical offset + source origin
    -> global logical point
    -> monitor-relative absolute pointer target
```

Output origins may be positive, negative, or offset. Rotated outputs are captured in display
orientation and the frame dimensions are validated before mapping.

### Input

The default backend is a pure-Python Wayland client. It binds
`zwlr_virtual_pointer_manager_v1` version 2 per output and uses
`zwp_virtual_keyboard_manager_v1` with a generated XKB keymap. Each required keysym receives a
dedicated keycode; non-ASCII characters use `U<hex>` keysyms. No `/dev/uinput`, root process, or
input daemon is required.

`wtype` is an unprivileged keyboard-only fallback. `ydotool` is a privileged uinput fallback and
is off by default.

### Browser lane

When enabled, the agent launches a Chromium-family browser with a private throwaway profile,
`--password-store=basic`, and an ephemeral CDP port bound to loopback. The in-tree CDP and
WebSocket clients provide semantic navigation, element, text, tab, and input operations. There is
no Playwright dependency and CDP pipe mode is not implemented.

The semantic browser lane and visual actions targeting the browser share an `exclusive()` lock so
they cannot interleave.

### Structured tools

Filesystem, Git, process, systemd, container, clipboard, and shell tools first build inert plans.
Each plan contains a normalized intent and an execution closure. The router authorizes the intent
before calling the closure. Child processes receive a reduced environment, bounded output, a
timeout, and an independent process group.

## Access stages

Stages limit *where* capabilities may act; policy limits *what* may happen.

| Stage | Name | Scope |
| --- | --- | --- |
| A | `observe` | Screenshots and structured desktop state; no input or control |
| B | `headless` | Control only on the agent-created virtual output |
| C | `workspace` | Control only on one configured physical workspace |
| D | `desktop` | Desktop-wide scope; policy still applies |

The default is Stage A. A wider stage does not turn confirmations or denials into allows.

## Measured behavior

Measurements on the target environment establish these reference points, not universal service
level guarantees:

- A full 2560x1600 capture on a 1.6x panel took about 1.3 seconds with PNG level 6.
- A 1280x800 headless capture took 98 ms with PNG level 1.
- `observe()` with a 1000-pixel maximum frame took 178 ms.
- Per-output absolute pointer mapping was exact at 4 of 4 measured points; move plus readback took
  1.4 ms.
- Thirty-five Unicode characters were typed byte-exact in 30 ms.
- A headless output was created and enabled in about 50 ms.

## Version 0.1 boundaries

The release does not implement KDE, GNOME, or X11 backends; CDP pipe mode; or an elicitation UI
other than the UI supplied by Codex. Policy inference is not a sandbox and is explicitly bounded in
[policy.md](policy.md).
