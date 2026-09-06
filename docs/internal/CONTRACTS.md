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

## Architecture (locked 2026-09-05 — read carefully)

**This project NEVER uses the OpenAI API, API keys, or API billing.** GPT-6 Astra is reached
exclusively through the **Codex CLI authenticated with "Sign in with ChatGPT"** (subscription
allowance). Our deliverable is a **local MCP server** (stdio) that Codex launches; Astra calls
our tools; we return text, structured state and **screenshots as MCP image content blocks**.

    GPT-6 Astra -> Codex (ChatGPT OAuth) -> MCP stdio -> astra-linux-agent
                                                     -> policy engine -> capability router
                                                     -> Hyprland IPC / Wayland input / grim / tools

Verified live on codex-cli 0.153.4 with gpt-6-astra: MCP image-only, text+image, and
image+structuredContent results are all SEEN by the model; a screenshot -> click -> screenshot
loop succeeds; `view_image` on a saved PNG works as a fallback. Non-interactive `codex exec`
needs `--approve-for-me` (approval_policy is forced to `never`); interactive Codex honours
`[mcp_servers.<name>] default_tools_approval_mode = "auto"|"prompt"|"writes"|"approve"`.
Codex advertises MCP elicitation support (`elicitation/create`), which is how our policy
engine's CONFIRM decisions reach the human.

Never write code that calls api.openai.com or reads OPENAI_API_KEY.

## Verified environment facts (measured, do not re-assume)

- Target: Hyprland **0.56.2**, Omarchy 4.0.1 (Arch), Python 3.14, Wayland.
- Model: `gpt-6-astra`, reached ONLY through ChatGPT-authenticated Codex (see Architecture).
- Capture: `grim` takes `-o <output>`, `-g "<x>,<y> <w>x<h>"` in **logical**
  coordinates, `-s <scale>` (image px per logical unit), `-t png|jpeg`,
  `-l <0-9>`, `-c` (cursor), `-T <foreign-toplevel-id>`.
- Input: `zwlr_virtual_pointer_manager_v1` (v2) and `zwp_virtual_keyboard_manager_v1`
  (v1) are advertised and usable **unprivileged**. `motion_absolute` maps linearly
  onto the bound output's logical box (verified exactly).
