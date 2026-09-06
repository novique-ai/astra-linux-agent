# Security Policy

## Reporting a Vulnerability

Report suspected vulnerabilities privately through [GitHub Security Advisories](https://github.com/novique-ai/astra-linux-agent/security/advisories/new). Do not open a public issue, discussion, or pull request for an unpatched vulnerability.

Please include the affected version or commit, required configuration, reproduction steps, impact, and any suggested mitigation. Remove credentials, tokens, personal information, and unrelated sensitive data from reports and attachments.

Maintainers will acknowledge a report as soon as practical, investigate it, and keep the reporter informed of material progress. We follow a 90-day coordinated-disclosure period beginning when maintainers receive a reproducible report. We may publish sooner when a fix is broadly available and coordinated with the reporter, or extend the period when affected parties need more time to deploy a fix safely.

## Scope

Security reports are especially welcome for:

- Policy bypasses or incorrect authorization decisions.
- Cross-lane escapes that allow an operation outside its authorized capability lane.
- Secrets exposed through audit logs or other diagnostic output.
- Chrome DevTools Protocol (CDP) exposure or unintended browser control.
- Input-injection flaws that result in elevated privileges or operations beyond user intent.

Reports about supported versions and configurations are prioritized. Findings that require an already-compromised account and have no additional security impact may be closed as out of scope.

## Safe Operation

This software gives an AI agent eyes and hands on a desktop. It must never run as root or be exposed on a network. Run it as an unprivileged local user, keep its policy controls enabled, and grant only the minimum desktop and browser access needed.

This project uses Codex with ChatGPT sign-in only.
