# ADR 0003: Wayland input backend

## Status

Accepted.

## Context

Computer use needs absolute pointer control, buttons, scrolling, dragging, key chords, and Unicode
text across scaled physical and virtual outputs. Kernel uinput requires elevated access and bypasses
compositor attribution. Existing helper programs split pointer and keyboard coverage.

On Hyprland 0.56.2, `zwlr_virtual_pointer_manager_v1` version 2 and
`zwp_virtual_keyboard_manager_v1` are advertised and usable without privilege. Measured
per-output `motion_absolute` mapping was exact at four of four points, with move plus cursor
readback taking 1.4 ms. Thirty-five Unicode characters were typed byte-exact in 30 ms.

## Decision

Implement a minimal pure-Python Wayland client in-tree. Bind each virtual pointer to the output
containing its target and send monitor-relative logical coordinates with that output's logical
extent. Use `zwlr_virtual_pointer_v1` for motion, buttons, axes, and frames.

Use `zwp_virtual_keyboard_v1` with a dynamically generated XKB keymap. Allocate one keycode per
needed keysym, use standard named keysyms for ASCII and controls, and use `U<hex>` for non-ASCII.
Upload the keymap through a sealed memory file descriptor.

Retain `wtype` as an unprivileged keyboard-only fallback. Retain `ydotool` as an explicit,
privileged uinput fallback that is off by default.

## Consequences

- Default input needs no helper daemon, root process, or `/dev/uinput` access.
- Per-output binding works for fractional-scale, offset, negative-origin, and headless layouts.
- The in-tree client implements only the Wayland interfaces and messages this project needs.
- Hyprland permission policy can still gate newly connected keyboards.
- `wtype` cannot supply pointer operations; `ydotool` weakens compositor-level attribution.

## Alternatives considered

- **ydotool as default:** rejected because it requires uinput access and bypasses compositor
  permission attribution.
- **wtype as default:** rejected because it has no pointer backend.
- **A general Wayland binding library:** rejected to avoid a large runtime dependency for a small,
  stable protocol subset.
- **Hyprland cursor dispatch only:** rejected because it does not provide the complete portable
  button, axis, and keyboard surface.
