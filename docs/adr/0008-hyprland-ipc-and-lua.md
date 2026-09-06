# ADR 0008: Hyprland IPC and Lua compatibility

## Status

Accepted.

## Context

Version 0.1 targets Hyprland 0.56.2. Hyprland exposes a request socket at `.socket.sock` and an
event socket at `.socket2.sock` under its XDG runtime instance directory. Prefixing requests with
`j/` returns JSON state.

Hyprland 0.55 and newer can use Lua configuration. In that mode, legacy text `dispatch` and
`keyword` commands are rejected even though state requests remain available. Desktop actions,
window targeting, output configuration, and watch-before-act synchronization must work with both
parser modes.

## Decision

Use the Hyprland UNIX sockets directly; do not spawn `hyprctl` for backend operations. Keep one
persistent event-socket pump and fan normalized events out to bounded subscriber queues. Establish
an event watch before the corresponding action whenever completion depends on an event.

Detect parser mode once by issuing the harmless `dispatch no_op` probe. If the response indicates
Lua dispatch, run actions with the `repl` command and `hl.dispatch(hl.dsp.*)` expressions. Continue
using legacy dispatchers with classic configuration.

Address windows internally as `address:0x...` but expose handles derived from Hyprland `stableId`
as `win-<hex>`. Launch-to-workspace in Lua uses an exec rule table such as
`{ workspace = "N silent" }`. Configure Lua outputs with `hl.monitor({...})`; use the legacy
monitor keyword only when accepted.

## Consequences

- State reads are structured and avoid parsing `hyprctl` presentation output.
- The event pump supports quiet detection and race-free watch-before-act expectations.
- One backend supports both classic and Lua parser modes on the target series.
- Raw window addresses remain an implementation detail and are refreshed from live state.
- Lua API changes in future Hyprland releases require explicit compatibility work and live tests.

## Alternatives considered

- **Spawn `hyprctl` for every operation:** rejected because it adds process overhead, output parsing,
  and weaker event coordination.
- **Legacy dispatch only:** rejected because Hyprland 0.55+ Lua configuration refuses it.
- **Lua only:** rejected because classic configurations remain valid targets.
- **Poll state after acting:** retained only as bounded fallback; rejected as the primary mechanism
  because fast transitions can be missed and polling adds latency.
- **Expose native addresses as handles:** rejected because addresses can be recycled after a window
  closes.
