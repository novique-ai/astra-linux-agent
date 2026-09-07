# ADR 0005: Browser control

## Status

Accepted.

## Context

Visual browser control is broadly applicable but inefficient for tasks that have stable semantic
targets. A browser lane needs navigation, DOM selection, text extraction, input, and tabs without
granting remote CDP access or mixing an automation profile with the user's normal browser state.
Semantic and visual operations must not interleave against the same window.

## Decision

Launch a Chromium-family browser with a new private throwaway profile, a kernel-selected ephemeral
port, `--remote-debugging-address=127.0.0.1`, and `--password-store=basic`. Reject extra arguments
that override CDP binding, port, pipe, profile, or password-store controls. Validate that every
resolved CDP WebSocket address is loopback.

Implement HTTP discovery with `httpx` and implement CDP plus RFC 6455 WebSocket transport in-tree.
Expose semantic navigation, selectors, clicks, text, snapshots, waits, and tabs. Authorize browser
launch, connection, and operations through the shared policy model.

Use one reentrant `exclusive()` control lock for semantic operations and visual actions targeting
the browser window. Do not implement Playwright or CDP pipe mode in version 0.1.

## Consequences

- The browser lane adds one Python runtime dependency, `httpx`, for loopback HTTP discovery.
- A temporary profile avoids cookies, extensions, credentials, and keyring coupling from the normal
  browser profile.
- CDP is reachable only through local loopback while the managed browser is running.
- Semantic operations and visual input cannot race when both use the shared lock.
- Web content remains untrusted and the throwaway profile is not an operating-system sandbox.

## Alternatives considered

- **Playwright:** rejected because its runtime and browser-management dependency surface is larger
  than required.
- **Remote or user-supplied CDP endpoints:** rejected for the managed path because they enlarge the
  network and credential boundary.
- **The user's existing browser profile:** rejected to avoid exposing persistent credentials and
  state.
- **Visual control only:** retained as a fallback, but rejected as the only interface because
  semantic operations are more deterministic and compact.
- **CDP pipe mode:** deferred beyond version 0.1.

Note (0.1.0): when `[browser] enabled = true`, the browser process starts together with the MCP server
(policy rule `browser.launch`, LOW/ALLOW); lazy start on first `browser_*` call is a planned refinement.
