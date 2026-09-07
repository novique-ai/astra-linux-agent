# Security model

## Trust boundary

astra-linux-agent turns model requests into local desktop, browser, filesystem, process, and tool
actions. A model instruction is untrusted input. The capability router, access stage, policy rules,
Codex MCP approvals, and human confirmation form the authorization boundary.

The agent runs with the invoking user's operating-system privileges. It is not a container,
mandatory-access-control policy, or privilege-separation boundary. A permitted action can have the
same effects as the user performing it directly.

## Authentication and network boundary

GPT-6 Astra is reached only through Codex authenticated with **Sign in with ChatGPT**. This project
does not call the OpenAI API, read an API key, or participate in API billing. It does not proxy,
spoof, scrape, or circumvent ChatGPT authentication.

The MCP server uses child-process stdio and opens no MCP listener. The optional browser binds CDP
to an ephemeral loopback port, rejects endpoints that resolve outside loopback, uses a private
throwaway profile, and deletes that profile on shutdown. It starts Chromium with
`--password-store=basic` so the throwaway profile does not interact with a desktop keyring.

This is an independent project and is not affiliated with or endorsed by OpenAI.

## Authorization controls

Every routed operation is represented by an `Intent` containing a lane, action, resource, and
structured details. Ordered TOML rules assign one consequence level and one decision:

- `OBSERVE`, `LOW`, `LOCAL`, `CONSEQUENTIAL`, or `PRIVILEGED`;
- `ALLOW`, `CONFIRM`, or `DENY`.

Rules can mark operations `never_grantable`. Temporary grants may lift matching `CONFIRM`
decisions but never a `DENY` or a `never_grantable` rule. `CONFIRM` fails closed when no human
confirmation path is available. In Codex, confirmation is carried by MCP form elicitation.

Access stages separately constrain location: observe-only, the agent's headless output, one
workspace, or the full desktop. Policy remains active at every stage.

## Emergency controls

Non-observation actions are denied when either stop mechanism is active:

- The persistent kill-switch flag defaults to `$XDG_RUNTIME_DIR/astra-linux-agent/STOP`.
- The in-process kill switch covers the current server even before filesystem state is re-read.
- `astra-agent stop` creates the flag; `astra-agent resume` removes it.
- Cursor drift from the router's expected position is treated as human input. Human input wins,
  engages takeover, and pauses automation until release or the configured quiet interval.
- Shutdown asks the input backend to release held keys and pointer buttons.

Cursor drift detects pointer takeover; it is not a complete monitor of all physical keyboard or
input-device activity.

## Audit and redaction

Authorization decisions and grant changes are appended as rotating JSONL. The default path is
under `$XDG_STATE_HOME/astra-linux-agent/`. Records contain session, lane, action, resource,
decision, rule, reason, outcome, timing, and redacted details.

Redaction covers common authorization headers, bearer values, API and service token forms, PEM
material, credential assignments, high-entropy strings, binary data, screenshot fields, and all
clipboard content. Redaction reduces exposure; it cannot prove that arbitrary sensitive prose is
absent. Protect the state directory with normal user permissions and choose conservative retention.

## Desktop and input controls

The default input path is an unprivileged Wayland client using virtual-pointer and
virtual-keyboard protocols. It does not require `/dev/uinput`. `ydotool` does require uinput access,
injects below compositor attribution, and is disabled by default; enabling it weakens the boundary.
`wtype` is unprivileged but supports only keyboard input.

Hyprland's `ecosystem.enforce_permissions` is disabled by default. When enabled, compositor rules
can gate direct screencopy and newly connected keyboards. Use narrow `hl.permission` rules as
described in [headless.md](headless.md), and restart Hyprland after changing them.

The router denies input while the desktop session is locked. Public window references use
Hyprland stable IDs; native window addresses stay inside the backend.

## Browser controls

Browser operations are policy-authorized before launch, connection, and semantic action. CDP HTTP
discovery uses `httpx` with environment proxy inheritance disabled. The CDP and visual browser
lanes share one exclusion lock to prevent interleaved control.

A throwaway profile is isolation from the user's normal browser state, not a web sandbox. Pages
remain hostile content, downloads can be dangerous, and allowed navigation or input may disclose
data visible to the agent.

## Known limitations

Terminal intent inference is heuristic. It recognizes typed text and submitted keypresses in known
terminal-class windows, but it cannot see commands assembled through clipboard paste, history
recall, aliases, a GUI run dialog, or a terminal application it does not recognize. Do not use it
as the sole shell boundary. Restrictive stages, narrow workspace roots, conservative rules, Codex
approval mode, and human confirmation provide defense in depth.

Screenshot access exposes whatever is visible in the captured scope. Structured desktop state
exposes titles, application IDs, geometry, workspace membership, and focus. Headless mode reduces
interaction with physical outputs but does not create an OS security domain.

Version 0.1 has no KDE, GNOME, or X11 backend and no elicitation UI beyond Codex's. Review the
configured policy and the effective desktop environment before widening beyond Stage A.

## Emergency-stop key binding (optional)

Bind the stop file to a key so a human can halt the agent without reaching a terminal. Pick a chord
that is free in your configuration (`hyprctl binds` lists the ones in use). Hyprland with the Lua
config:

```lua
hl.bind("SUPER + SHIFT + ESCAPE", "Emergency-stop astra-linux-agent",
  hl.dsp.exec_cmd("astra-agent stop --reason keybind"))
```

Classic `hyprland.conf`:

```
bind = SUPER SHIFT, Escape, exec, astra-agent stop --reason keybind
```

`astra-agent resume` clears the stop and any human-takeover flag. The stop file itself is
`$XDG_RUNTIME_DIR/astra-linux-agent/STOP`; `touch`ing it from any script has the same effect.
