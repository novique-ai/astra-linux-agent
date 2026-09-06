# ADR 0004: Cross-tool policy model

## Status

Accepted.

## Context

The same consequence can be requested through structured tools, compositor actions, browser CDP,
or visual keyboard input. Per-tool allowlists would permit route substitution: a denied shell tool
could otherwise be bypassed by typing the command into a terminal.

No policy can fully infer user intent from pixels and input events. Clipboard paste, history recall,
aliases, GUI run dialogs, and unrecognized terminal programs hide relevant shell semantics.

## Decision

Normalize every routed operation to one `Intent` vocabulary containing action, lane, resource,
details, and optional raw text. Classify it with an ordered TOML rule set into one consequence level
(`OBSERVE`, `LOW`, `LOCAL`, `CONSEQUENTIAL`, or `PRIVILEGED`) and one decision (`ALLOW`,
`CONFIRM`, or `DENY`). First match wins.

Require structured tools to produce inert `ToolPlan` objects so policy authorization precedes the
execution closure. Infer text typed into recognized terminal-class windows as `shell.run`, retain
pending text until submission, and check command segments and privilege prefixes.

Layer policy with stages A through D, Codex MCP approval, fail-closed human confirmation, temporary
TTL grants, `never_grantable` rules, the kill switch, human takeover, and redacted audit logging.

## Consequences

- Equivalent consequences receive comparable decisions across execution lanes.
- Rules are inspectable, explainable, and testable without executing an action.
- Grants can lift only matching `CONFIRM` decisions, never denials or emergency state.
- Terminal inference reduces an obvious bypass but does not create a complete mediation boundary.
- Deployments must treat stage scope and Codex approval as required defense in depth.

## Alternatives considered

- **Independent policy per tool:** rejected because route substitution creates inconsistent results.
- **Prompt for every mutation:** rejected because consequence classes and narrow grants provide more
  usable, auditable control without silently allowing unknown actions.
- **Terminal inference as a complete shell sandbox:** rejected as technically dishonest given the
  unobservable command-construction paths.
- **Model self-policing:** rejected because authorization must be enforced below model output.
