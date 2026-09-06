# Implementation brief — astra-linux-agent

You are implementing one module of a **public open-source** Python project:
a Linux-native computer-use host that lets OpenAI's `gpt-6-astra` model observe
and control a Wayland/Hyprland desktop.

## Hard rules (non-negotiable)

1. **This repository will be public.** Never write: credentials, API keys, tokens,
   hostnames, tailnet names, usernames, private network details, or absolute paths
   under anyone's home directory. Use XDG paths resolved at runtime, environment
   variables, and config files. No machine-specific identifiers anywhere.
2. **Python >= 3.11**, standard library first. The only permitted third-party
   runtime dependency is `httpx`. Dev-only: pytest, ruff, mypy. Do not add
   frameworks. If you think you need another dependency, write a stdlib version.
3. **Full type annotations**, `from __future__ import annotations`, dataclasses
   with `slots=True` where sensible. Code must pass `ruff check` (line-length 100,
   rules E,F,W,I,UP,B,C4,SIM,RUF) and `mypy`.
4. **Every consequential operation must be routed through the policy engine.**
   No module may execute a shell command, write a file, or send input directly;
   it declares an intent and the router/policy layer decides. (The policy module
   itself is the exception — it *is* that layer.)
5. **Tests are part of the deliverable.** Put unit tests in `tests/unit/`, and
   mark anything needing a real desktop / API / browser with the pytest markers
   `live_desktop`, `live_api`, `live_browser` (these are excluded by default).
   Ordinary CI must pass with no compositor, no API key, and no browser.
6. **No `time.sleep()` as a synchronisation primitive** in production paths.
   Wait on an event or poll a predicate with a timeout.
7. Do not invent files outside the paths you are told to own. Do not edit
   `geometry.py`, `desktop/model.py`, or `desktop/coordinates/` — they are frozen
   contracts owned by the integrator.

## Frozen contracts you build against

`src/astra_linux_agent/geometry.py`
: `Point(x,y)`, `Size(width,height)`, `Rect(x,y,width,height)` with
  `.left/.top/.right/.bottom/.center/.origin/.size/.area`, `.contains(Point)`,
  `.intersects/.intersection`, `.clamp(Point)`, `.translated`, `.scaled`,
  `.as_int_tuple()`. Helpers `transform_is_rotated(int)`, `transform_is_flipped(int)`.

`src/astra_linux_agent/desktop/model.py`
: `Monitor(name, monitor_id, logical: Rect, pixel_width, pixel_height, scale,
  transform, refresh_hz, focused, disabled, dpms_on, make, model, description,
  active_workspace_id, is_virtual)`;
  `Workspace(workspace_id, name, monitor_name, window_count, is_special)`;
  `Window(handle, title, app_id, rect, workspace_id, workspace_name, monitor_name,
  pid, mapped, hidden, visible, floating, fullscreen, focused, xwayland, pinned,
  accepts_input, focus_order, native_address)`;
  `CursorState(position, monitor_name)`; `SessionState(locked, idle_ms, compositor,
  compositor_version)`;
  `CaptureFrame(png, image_width, image_height, source_rect, capture_scale, target,
  monitor_name, window_handle, transmit_scale, transform, captured_at, media_type)`;
  `DesktopObservation(frame, monitors, windows, workspaces, active_window,
  active_workspace_id, cursor, session, observed_at)` with `.to_model_json()`.

`src/astra_linux_agent/desktop/coordinates/`
: `CoordinateMapper(monitors)` with `image_to_logical(x, y, frame) -> Point`,
  `logical_to_image(p, frame) -> Point`, `monitor_for_point`, `monitor_by_name`,
  `nearest_monitor`, `layout_bounds`, `resolve_pointer_target(p, clamp=True) ->
  PointerTarget`, static `plan_transmit_scale(w, h, max_dim)`,
  static `native_capture_scale(monitor)`. `UnmappedPointError`.
  **All coordinate arithmetic in the project happens here and nowhere else.**

## Verified environment facts (measured, do not re-assume)

- Target: Hyprland **0.56.2**, Omarchy 4.0.1 (Arch), Python 3.14, Wayland.
- OpenAI model id **`gpt-6-astra`** exists and is served by the Responses API.
- The computer tool is declared as exactly **`{"type": "computer"}`** — it takes
  **no** `display_width`, `display_height` or `environment` parameters.
  `computer_use_preview` is **rejected** for this model.
- A `computer_call` item carries **exactly one of** `action` (single, legacy) or
  `actions` (a batched array). Action `type` enum, verified against the live API:
  `screenshot`, `click`, `double_click`, `scroll`, `type`, `wait`, `keypress`,
  `drag`, `move`.
  Required fields, verified: `click` -> `button` (+ `x`,`y`); `double_click` -> `x`,`y`;
  `scroll` -> `x`,`y` (+ `scroll_x`,`scroll_y`); `type` -> `text`;
  `keypress` -> `keys` (array); `drag` -> `path`; `move` -> `x`,`y`;
  `wait` and `screenshot` take no required fields.
- Results are returned as an input item:
  `{"type":"computer_call_output","call_id":<id>,"output":{"type":"input_image",
  "image_url":"data:image/png;base64,<b64>","detail":"original"}}`.
  `acknowledged_safety_checks: [{id, code, message}]` is accepted on that item
  (ids must match `[A-Za-z0-9_-]+`).
- Continuation uses `previous_response_id`.
- Capture: `grim` takes `-o <output>`, `-g "<x>,<y> <w>x<h>"` in **logical**
  coordinates, `-s <scale>` (image px per logical unit), `-t png|jpeg`,
  `-l <0-9>`, `-c` (cursor), `-T <foreign-toplevel-id>`.
- Input: `zwlr_virtual_pointer_manager_v1` (v2) and `zwp_virtual_keyboard_manager_v1`
  (v1) are advertised and usable **unprivileged**. `motion_absolute` maps linearly
  onto the bound output's logical box (verified exactly).
