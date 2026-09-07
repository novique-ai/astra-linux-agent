# Benchmarks (0.1.0)

Measured with `scripts/benchmark.py --samples 40 --pointer` on a live Hyprland 0.56.2 session
(Lua config parser), two outputs: a 3440×1440 @ 1.0 ultrawide (focused during the run) and a
2560×1600 @ 1.6 panel. Numbers are wall-clock milliseconds inside the agent process; the
compositor, `grim`, and the Python interpreter were otherwise idle. Reproduce with the script;
do not copy these numbers into other documents as promises.

| measurement | n | median ms | p95 ms | min | max |
|---|---|---|---|---|---|
| Hyprland IPC `j/monitors` | 30 | 0.4 | 0.7 | 0.4 | 0.7 |
| Hyprland IPC `j/clients` | 30 | 0.4 | 0.8 | 0.3 | 1.7 |
| structured observe (no pixels) | 30 | 1.6 | 3.7 | 1.4 | 102.6¹ |
| grim, 3440×1440 native, PNG level 1 | 15 | 297.9 | 352.9 | 271.1 | 358.8 |
| grim, 3440×1440 at scale 1 (same size) | 15 | 292.8 | 349.4 | 233.1 | 360.3 |
| `observe()` with frame, `max_dimension = 1400` | 15 | 512.2 | 611.3 | 479.8 | 667.3 |
| `wait_stable` on an idle desktop, quiet 200 ms | 5 | 200.8 | 201.4 | 200.6 | 201.4 |
| compositor event round trip (dispatch → socket2 → watcher) | 30 | 0.9 | 1.8 | 0.4 | 2.1 |
| pointer `motion_absolute` + IPC cursor read-back | 40 | 3.5 | 28.1 | 0.9 | 67.1 |
| pointer placement exact (random targets, whole output) | 40 | **40/40** | | | |

¹ first call pays the session-lock probe (`loginctl`); it is cached for 2 s afterwards.

Earlier in the same session, on the 2560×1600 @ 1.6 panel and a 1280×800 headless output:

| measurement | value |
|---|---|
| full 2560×1600 capture, PNG level 6 | ≈ 1.3 s (level 6 is why the default is level 1) |
| headless 1280×800 capture, level 1 | 98 ms |
| headless output create + enable | 53 ms |
| `observe()` on the headless output, 1000 px max | 178 ms |
| pointer move + read-back on the headless output | 1.4 ms, 4/4 exact |
| 35 Unicode characters typed via the virtual keyboard | 30 ms, byte-exact |
| `window_opened` event after `exec` of a terminal | 0.28 s |
| time until a monitor-profile daemon (hyprmoncfg 1.16) disabled the headless output | 2.4 s |

## Model-in-the-loop (Codex 0.153.4, `gpt-6-astra`, ChatGPT sign-in)

| scenario | result |
|---|---|
| MCP image-only / text+image / image+structuredContent tool result seen by the model | 3/3 correct scene descriptions |
| saved PNG + `view_image` fallback | correct, with pixel-accurate coordinates |
| simulated GUI: screenshot → click at the reported centre → screenshot | clicked (70,150) — exact centre; state change confirmed |
| real desktop, stage `observe`: `desktop_state` + `computer_screenshot` | window count, focused app/title and scene description all correct |
| browser lane (headless Chromium, CDP): navigate, snapshot, type, 3× click, toggle, read | server-side state confirmed: `click_count 3`, text typed, toggle on — 9 audited calls |
| stage `headless`, real Chromium app window on the isolated output: launch → screenshot → click button → click field → type → verify → close | `click_count 1`, `text_input "astra was here"`, window closed — 6 `computer_*` calls, ≈34 k tokens |
| deterministic `computer_click(840,233)` through the router on that window | mapped to logical (4280,233), 259 ms, counter incremented |
| tokens per single-tool turn (`codex exec`, with the IDE's own hooks) | ≈ 12–16 k |

Pointer placement was 17/20 and 35/40 exact before the sub-pixel targeting fix (the compositor
truncates `x / x_extent × width` in floating point; aiming at the pixel centre removed every miss).
