# Installation

## Requirements

- Linux with a Wayland session and Hyprland 0.56.2 as the tested compositor target.
- Python 3.11 or newer.
- `grim` for screenshots.
- Codex CLI 0.153.4 is the minimum tested version for the GPT-6 Astra integration. Version 0.151.0
  rejects `gpt-6-astra` with “requires a newer version of Codex.” Use 0.153.4 or a compatible newer
  release.
- A Codex login created with **Sign in with ChatGPT**.

The only effective third-party Python runtime dependency is `httpx`, used by the optional browser
lane. The Wayland, Hyprland IPC, MCP, CDP, WebSocket, and PNG implementations are in-tree.

Optional external programs are `wl-copy` and `wl-paste` for clipboard tools, `wtype` for the
keyboard-only input fallback, `ydotool` plus its privileged daemon for the uinput fallback, and a
Chromium-family browser for semantic browser control.

## Install from a checkout

Use an isolated environment:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install .
```

For development tools, install the `dev` extra:

```sh
python -m pip install -e '.[dev]'
```

No OpenAI API key is required or used. Do not add one to the configuration.

## Authenticate Codex

Install a current Codex CLI, then use its supported interactive login:

```sh
codex login
codex login status
```

Choose **Sign in with ChatGPT**. The agent never receives, stores, proxies, or emulates those
credentials; Codex owns authentication and subscription accounting.

## Create configuration

Write the documented defaults to the XDG configuration directory:

```sh
astra-agent config init
```

The default location is `$XDG_CONFIG_HOME/astra-linux-agent/config.toml`, or the conventional XDG
fallback when `XDG_CONFIG_HOME` is unset. An explicit file may be selected with `--config` or
`ASTRA_AGENT_CONFIG`.

The generated configuration starts at `stage = "observe"`. Keep that default for the first run.
See [policy.md](policy.md) before enabling input and [headless.md](headless.md) for Stage B.

## Check the desktop environment

Run the live diagnostics inside the intended Wayland session:

```sh
astra-agent doctor
```

The command checks the compositor connection, Hyprland parser mode, `grim`, Wayland virtual input
protocols, optional helpers, Codex authentication, MCP registration, and monitor-profile daemons.
It does not configure the system.

## Register with Codex

Register the stdio server:

```sh
astra-agent codex install
astra-agent codex status
```

Installation invokes the equivalent of:

```sh
codex mcp add astra-linux-agent -- astra-agent mcp
```

It also sets the configured interactive approval mode in
`[mcp_servers.astra-linux-agent]` as `default_tools_approval_mode`. Supported values are `auto`,
`prompt`, `writes`, and `approve`; the generated configuration uses `prompt`.

Interactive Codex honors that MCP approval setting. Non-interactive `codex exec` forces
`approval_policy=never`, so calls to this MCP server require:

```sh
codex exec --approve-for-me 'Use astra-linux-agent to take a screenshot.'
```

Treat `--approve-for-me` as a separate Codex-side approval choice. The agent's own stage and policy
checks still apply.

## First run

Start interactive Codex and request desktop state or a screenshot. Stage A exposes observation but
rejects input and desktop control. Screenshots are returned as MCP image content; text state is
included alongside the image. Saving a PNG and inspecting it with Codex `view_image` is a fallback
when a client cannot consume image blocks directly.

The tested Codex 0.153.4 path with `gpt-6-astra` successfully consumed image-only, text-plus-image,
and image-plus-`structuredContent` results, and completed a screenshot, click, screenshot loop.
Leave `include_structured_content = false` unless the deployed Codex version is known to preserve
the image `content` array.

## Upgrade and removal

Upgrade the Python package using the same environment, rerun `astra-agent doctor`, and restart
Codex so it launches the new server process. Remove the registration with:

```sh
astra-agent codex uninstall
```

This project is independent and is not affiliated with or endorsed by OpenAI. It uses supported
Codex authentication and MCP mechanisms only.
