# Security Policy

## Scope

Agent Command Center coordinates local-first agents, execution grants, takeover approvals, and ACP subprocess channels. Security-critical boundaries include:

- **No committed secrets or local trial artifacts**: Keep API keys, tokens, `.acc/` databases, screenshots, and non-redacted `trials/` logs out of the public repository.
- **Subprocess execution**: Use list-form `subprocess.Popen` arguments (no `shell=True`).
- **ACP permission & scope gating**: `denied_paths` must take precedence over `allowed_paths`, `edit` operations without a resolvable path must be denied, and unrecognized permission option kinds should fail closed rather than auto-selecting an unknown option.
- **Optimistic concurrency & takeover expiry**: State transitions should enforce `fence` checks and must not reuse expired `approved` takeover records.

## Reporting a Vulnerability

Please report security issues privately through GitHub Security Advisories for `zhengmin486/Agent-Command-Center` rather than opening a public issue with sensitive details or exploit payloads.

Include:
- Affected component/file and version/commit
- Minimal reproduction steps
- Expected vs. actual behavior (especially around scope/grant bypass or data exposure)
