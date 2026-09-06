# ADR 0002: Codex and MCP integration

## Status

Accepted.

## Context

GPT-6 Astra must receive Linux screenshots and invoke local computer-use tools through supported
Codex extension mechanisms. The project must not call the OpenAI API, use API keys, or emulate
ChatGPT authentication.

Live verification on codex-cli 0.153.4 with `gpt-6-astra` showed that image-only,
text-plus-image, and image-plus-`structuredContent` tool results are visible to the model. A
screenshot, click, screenshot loop succeeded. A saved screenshot inspected with Codex
`view_image` also worked. Codex 0.151.0 refused `gpt-6-astra` because the model requires a newer
Codex version.

## Decision

Expose the agent as a local stdio MCP server launched by Codex:

```text
GPT-6 Astra -> Codex (Sign in with ChatGPT) -> astra-agent mcp
```

Register it with `astra-agent codex install`, which uses `codex mcp add`. Require Codex 0.153.4 as
the minimum tested version. Return screenshots in MCP image content blocks with accompanying text
state. Keep `structuredContent` disabled by default because older Codex builds could discard the
entire `content` array when it was present (openai/codex#10334).

Use MCP elicitation for policy confirmation. Codex advertises form and URL elicitation; the agent
uses a form containing a required boolean confirmation and fails closed when elicitation is absent
or unsuccessful.

Document Codex-side approval separately: interactive Codex honors
`default_tools_approval_mode = auto|prompt|writes|approve`; non-interactive `codex exec` forces
`approval_policy=never` and therefore needs `--approve-for-me` for MCP tools.

## Consequences

- Authentication and subscription accounting stay entirely inside Codex.
- The MCP server has no network listener and logs only to standard error.
- Models receive pixels and structured desktop truth in one tool result.
- Compatibility defaults favor reliable image delivery over duplicate structured output.
- A local saved-file plus `view_image` path remains available as a client fallback.
- Codex approval and agent policy are independent, cumulative gates.

## Alternatives considered

- **OpenAI API client:** rejected; it would require API authentication and billing and violates the
  product boundary.
- **Browser automation of ChatGPT:** rejected; it would scrape or circumvent the supported
  authentication path.
- **Network MCP server:** rejected for the initial local-only integration because stdio reduces the
  exposed surface.
- **Structured content enabled by default:** rejected until supported Codex versions consistently
  retain image content alongside it.
