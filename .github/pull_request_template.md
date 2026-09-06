## Summary

Describe the problem and the focused change that addresses it.

## Policy and Security Impact

Explain which intents, policy decisions, capability lanes, and trust boundaries are affected. Write `None` only when the change cannot perform or authorize a consequential operation.

## Validation

List the automated and manual checks performed, including relevant denied paths and failure cases.

## Checklist

- [ ] I added or updated tests for behavior changes.
- [ ] I ran `ruff check`, `ruff format --check`, `mypy`, and the non-live pytest suite.
- [ ] I routed consequential operations through the policy layer.
- [ ] I added no secrets, personal data, or generated credentials.
- [ ] I added no hard-coded hostnames, usernames, private network details, or absolute machine paths.
- [ ] I updated public documentation when behavior changed.
- [ ] I kept this pull request focused and explained any new dependency.
