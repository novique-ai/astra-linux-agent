# Policy and access scope

## Two independent checks

Every capability request crosses two boundaries:

1. The stage scope decides whether the agent may act at that location.
2. The policy engine decides whether the consequence is allowed, needs confirmation, or is denied.

Passing one does not bypass the other. Stage D permits desktop-wide targeting but does not relax
policy. Stage A permits screenshots and structured observation but rejects control.

| Stage | Configuration | Allowed location |
| --- | --- | --- |
| A | `observe` | Observation only |
| B | `headless` | Agent-created virtual output |
| C | `workspace` | One configured workspace ID or name |
| D | `desktop` | Entire desktop |

## Intents and lanes

An intent records an action, lane, primary resource, structured details, and optional raw text.
Lanes include shell, filesystem, process, service, container, Git, network, browser, desktop, input,
clipboard, and capture. The same consequence should produce the same intent regardless of route.

For example, a structured `shell.run` request and text typed into a recognized terminal are both
classified as `shell.run`. Tools construct inert plans; the router authorizes the plan's intent
before its execution closure can run.

## Consequence levels

Levels are ordered:

| Level | Meaning |
| --- | --- |
| `OBSERVE` | Read-only state with no intended mutation |
| `LOW` | Local navigation or input with limited immediate consequence |
| `LOCAL` | Mutation confined to the local user or configured workspace |
| `CONSEQUENTIAL` | External, destructive, publishing, or substantial state change |
| `PRIVILEGED` | Credential, account, system, raw-device, or privilege boundary |

The level describes consequence; the decision controls execution:

- `ALLOW` executes after scope and emergency checks.
- `CONFIRM` requires a human response unless a matching active grant may lift it.
- `DENY` never executes through the router.

## Rule files

Rules are ordered TOML tables and first match wins. A custom file is selected with
`policy.rules_file`. Each rule requires `id`, `level`, and `decision`; common selectors are:

```toml
[[rules]]
id = "example"
lane = "filesystem"
action = "*.write"
resource_glob = "@inside_workspace"
level = "LOCAL"
decision = "CONFIRM"
never_grantable = false
reason = "local writes require review"
```

Selectors include `lane`, shell-style `action`, `resource_glob`, `resource_regex`,
`command_names`, and `argv_regex`. All specified selectors must match. The special resource globs
are:

- `@inside_workspace`: every candidate path resolves within a configured workspace root.
- `@outside_workspace`: no candidate path exists or at least one resolves outside all roots.
- `@credential`: common credential directories, filenames, and key material.
- `@allowed_app`: an application in the policy's `allowed_apps` set.

Unknown shell commands default to `LOCAL` plus `CONFIRM`; unclassified operations default to
`CONSEQUENTIAL` plus `CONFIRM`. Built-in rules deny credential paths, destructive disk utilities,
account and firewall mutation, recursive removal outside workspace roots, privilege escalation,
package-manager changes, and selected system-level operations. Review
`config/policy.default.toml` as the authoritative default rule order.

Test classification without execution:

```sh
astra-agent policy --shell 'git push origin main'
astra-agent policy --typed 'command --flag' --app kitty
astra-agent policy --lane filesystem --action fs.write --resource ./output.txt
```

## Confirmation and Codex approval

The MCP server carries `CONFIRM` decisions to Codex through `elicitation/create` form requests.
Missing elicitation capability, timeout, dismissal, malformed response, or confirmation-provider
error all fail closed.

Codex also has an independent MCP approval setting:

```toml
[mcp_servers.astra-linux-agent]
default_tools_approval_mode = "prompt" # auto | prompt | writes | approve
```

Non-interactive `codex exec` forces its approval policy to `never`; use
`codex exec --approve-for-me` when intentionally enabling MCP calls. Codex approval does not bypass
the agent's policy confirmation or stage scope.

## Grants

Grants match lane, action glob, and resource glob. They may have a TTL and scope label. A live grant
can convert a matching `CONFIRM` verdict to `ALLOW`; it cannot override `DENY`, stage scope, the
kill switch, human takeover, or a rule marked `never_grantable`.

Static session grants can be configured as `lane:action_glob` entries:

```toml
[policy]
grants = ["desktop:desktop.launch"]
```

Use narrow action and resource patterns and short TTLs for programmatic grants. Grant creation and
revocation are audited.

## Cross-lane terminal inference

Before keyboard input reaches a terminal-class window, the router accumulates typed text and parses
it without expansion. It recognizes common terminal application IDs and limited title markers,
splits shell control operators, and marks `sudo`, `doas`, or `pkexec` prefixes as privileged. A
submit key classifies pending text as a shell intent.

This inference is heuristic. It cannot see a command assembled through clipboard paste, shell
history recall, aliases, GUI run dialogs, or a command typed in an unrecognized terminal. It also
does not evaluate shell expansions. Restrictive stages, configured workspace roots, conservative
rules, Codex-side approvals, and human confirmation are required defense in depth.

## Emergency state and audit

The kill switch is active when its in-process state is engaged or when
`$XDG_RUNTIME_DIR/astra-linux-agent/STOP` exists. Human cursor drift engages a separate takeover
flag; human input wins. Both deny non-observation work.

Every authorization result is written to the rotating JSONL audit log. Clipboard content,
screenshot data, binary values, common credentials, and token-like strings are redacted. See
[security.md](security.md) for the residual risks and operational controls.
