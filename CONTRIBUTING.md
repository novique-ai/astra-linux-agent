# Contributing to astra-linux-agent

Thank you for helping improve astra-linux-agent. Please keep changes focused, policy-first, and suitable for a public repository.

## Development Setup

Python 3.11 or newer and [`uv`](https://docs.astral.sh/uv/) are required.

```bash
uv venv
uv pip install -e '.[dev]'
```

Run the local checks before submitting a change:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -q
```

The default pytest configuration excludes tests that require live external state. Apply these markers when appropriate:

- `live_desktop` for tests that require a running Wayland/Hyprland desktop.
- `live_browser` for tests that require a live supported browser.
- `live_codex` for tests that need a ChatGPT-authenticated Codex.

Run a live group explicitly only in a suitable, isolated environment, for example:

```bash
uv run pytest -m live_desktop
```

## Changes and Commits

- Route every consequential operation through the policy layer and include tests for allowed and denied behavior.
- Add or update tests for behavior changes. Unit tests belong in `tests/unit/`.
- Never commit secrets, personal data, machine-specific identifiers, or generated credentials.
- Do not hard-code hostnames, usernames, private network details, or absolute machine paths.
- Keep dependencies minimal and follow the project's formatting, linting, and typing rules.
- Use conventional-commit style for commit subjects, such as `feat: add window targeting` or `fix: deny stale confirmation`.

DCO-style sign-off is optional. Contributors who choose to use it may add a `Signed-off-by:` trailer with `git commit -s`.

## Pull Requests

Pull requests should explain the motivation, user-visible and security impact, policy decisions, and validation performed. Keep each pull request focused, include relevant tests, and confirm that no secrets or hard-coded machine paths were introduced. Changes that add a capability must define its policy behavior before performing the consequential operation.

## Issues

Search existing issues before opening a new one. Bug reports should include a minimal reproduction, expected and actual behavior, platform details, and sanitized logs. Feature requests should explain the use case, proposed policy boundary, alternatives, and security implications.

Report vulnerabilities privately according to [SECURITY.md](SECURITY.md), not in a public issue.
