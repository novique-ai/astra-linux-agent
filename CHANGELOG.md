# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Initial public project documentation and automation.

## [0.1.0] - 2026-09-06

First development release. "0.1.0" means:

- Codex (ChatGPT sign-in) reaches the desktop through the in-tree MCP server; screenshots are seen by `gpt-6-astra`.
- Hyprland observation (monitors, workspaces, windows with stable handles, cursor, lock) and event stream work on 0.56.
- Screenshots via `grim` with compositor-side downscaling; one coordinate mapper with exact pointer placement.
- Unprivileged pointer/keyboard input via Wayland virtual-pointer / virtual-keyboard protocols.
- Cross-tool policy engine (consequence levels, grants, kill switch, human takeover, audit log, MCP elicitation).
- Staged access model: observe → headless → workspace → desktop; headless output support on Hyprland.
- Semantic desktop tools, structured Linux tools, loopback-CDP browser lane, synthetic GUI test surface.
- Unit/integration suite, CI, docs and ADRs.

[Unreleased]: https://github.com/novique-ai/astra-linux-agent/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/novique-ai/astra-linux-agent/releases/tag/v0.1.0
