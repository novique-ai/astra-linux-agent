# Headless output mode

## Scope

Stage B creates a Hyprland headless output and confines pointer, keyboard, window, launch, and
workspace actions to that output. It is useful for an agent-owned workspace that does not disturb a
physical display. It is a scope boundary, not a container or separate login session; applications
still run as the invoking user and policy rules still apply.

Version 0.1 implements headless output management only for Hyprland 0.56.2.

## Configuration

Create or edit the XDG configuration file:

```toml
stage = "headless"

[display]
monitor = "ASTRA"

[display.headless]
enabled = true
name = "ASTRA"
width = 1280
height = 800
scale = 1.0
allow_monitor_daemon = false
```

The output name must contain only letters, digits, `_`, or `-`. Stage `headless` is rejected unless
headless creation is enabled.

The backend issues `output create headless <name>`, places the output to the right of existing
layout bounds by default, and configures its mode. It uses `keyword monitor` with classic config and
`hl.monitor({...})` through Lua-compatible IPC where required. The output is removed when the MCP
server shuts down if that server created or adopted it through enabled headless configuration.

Create or remove it manually for diagnosis:

```sh
astra-agent headless create
astra-agent headless remove
```

## Monitor-profile daemons

Pause any process that owns monitor profiles before creating a virtual output. This class includes
`hyprmoncfg`, `kanshi`, `shikane`, and similar hot-plug managers.

In measurement, `hyprmoncfg` disabled a newly created output 2.4 seconds after creation and
persisted `disabled = true`. Use:

```sh
hyprmoncfg unmanage
```

The agent detects common monitor-profile daemons and refuses headless startup by default. Set
`allow_monitor_daemon = true` or pass `astra-agent headless create --allow-daemon` only when the
daemon has been configured not to reclaim the output. This bypasses the refusal; it cannot prevent
the daemon from disabling the output.

## Hyprland permissions

Hyprland's [permission system](https://wiki.hypr.land/Configuring/Advanced-and-Cool/Permissions/)
is off by default. A hardened Lua configuration can enable it and allow the exact capture binary:

```lua
hl.config({
  ecosystem = {
    enforce_permissions = true,
  },
})

hl.permission({
  binary = "/usr/(bin|local/bin)/grim",
  type = "screencopy",
  mode = "allow",
})
```

Keyboard permission rules match the device name. If the configuration ends with a deny-all
keyboard rule, add a narrow allow rule for the virtual keyboard name reported by the compositor
before that rule:

```lua
hl.permission({
  binary = "<exact-virtual-keyboard-device-name-regex>",
  type = "keyboard",
  mode = "allow",
})
hl.permission({ binary = ".*", type = "keyboard", mode = "deny" })
```

Do not copy the placeholder literally. Inspect the connected keyboard name, escape it as a regular
expression, and keep the rule as narrow as possible. Permission configuration is not reloaded at
runtime; restart Hyprland after changing it.

## Verification

Run:

```sh
astra-agent doctor
astra-agent headless create
astra-agent observe --monitor ASTRA --out /tmp/astra-headless.png
```

Confirm that the reported logical dimensions match the configured mode divided by scale, the PNG
contains the intended output, and `doctor` reports both virtual input protocols. Then start Codex
and request `desktop_state`; the active and newly launched windows must remain on the headless
output.

On the measured target, creation and enablement completed in about 50 ms. A 1280x800 capture at
PNG compression level 1 took 98 ms, and pointer motion and capture were both verified on the
headless output. These are reference measurements, not timing guarantees.

## Coordinates and lifecycle

The headless monitor participates in the same global logical layout as physical monitors. Pointer
requests are mapped to monitor-relative logical coordinates and sent through a virtual pointer
bound to that output. Capture coordinates and input therefore remain correct even when the virtual
output has a non-zero or negative origin.

The agent retries mode application while an output is coming up, but persistent external profile
management wins. On clean shutdown it removes the configured virtual output. A crash may leave an
output behind; remove it with the command above before retrying.

## Floating windows from the user's desktop can land on the agent output

When a new output becomes the rightmost one, Hyprland clamps floating windows whose
position lies outside the layout onto it. A floating terminal from the user's desktop can
therefore appear on top of the agent's windows and receive the agent's clicks (observed with
a floating `btop` window during 0.1.0 testing). Symptoms: `computer_click` reports the click
landed in an unexpected `app_id`. Remedies: place the headless output at a far-away position
(`display.headless` position is chosen right of the layout by default), move the stray window
back with `desktop_move_window`, or close it. `desktop_state` shows which window is where.
