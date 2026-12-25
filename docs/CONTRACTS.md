# ACC Domain Contracts & Continuity Invariants

`prototype/acc_contracts.py` defines the pure-stdlib boundary contracts that anchor ACC's core loop (Issue #1) and failure-to-handoff acceptance criteria (Issue #2).

## Design Principles

1. **Explicit capability verification (`AdapterCapabilities`)**: Every native Agent/Session adapter capability (`discover`, `read_status`, `send_message`, `resume_session`, `cancel`, `read_result`) defaults to `UNKNOWN` until verified against a real interface.
2. **Failure attribution (`FailureKind`)**: Separates `AGENT_FAILED`, `SESSION_EXPIRED`, `QUOTA_EXHAUSTED`, and `NETWORK_ERROR` from `ACC_FAULT`.
3. **Evidence trust tiers (`EvidenceLevel`)**: Distinguishes `AGENT_CLAIM`, `ACC_RECORDED`, `INDEPENDENTLY_VERIFIED`, and `UNKNOWN`. `assert_can_mark_done()` rejects completion claims backed only by `AGENT_CLAIM`.
4. **Optimistic concurrency (`validate_fence_transition`)**: Ensures stale or late attempts cannot overwrite newer work state.
5. **Approval expiry semantics (`resolve_prior_approval`)**: Re-issues a new approval when a prior `APPROVED` record has expired (preventing deadlocks), reuses active `PENDING`/`APPROVED` records, and skips expired `PENDING` records.
6. **Fail-closed permission selection (`select_permission_option`)**: Rejects unrecognized ACP option prefixes by returning `None` (mapped to `{"outcome": "cancelled"}`) rather than silently falling back to `options[0]`.
7. **Unified error hierarchy (`AccContractError(ValueError)`)**: Composes cleanly with the kernel's `main()` error boundary.

## Adoption Roadmap (Into Existing Modules)

- `prototype/acc_acp.py`: Replace inline option-matching fallback in `_permission_outcome` with `select_permission_option(..., fail_closed=True)`.
- `prototype/acc_takeover.py`: Delegate prior-approval state handling in `request_takeover` to `resolve_prior_approval(...)`.
- `prototype/acc_observe_*.py` & future native adapters: Conform to `AgentAdapter` protocol and declare verified `AdapterCapabilities`.
- `prototype/acc_handoff_collect.py` & `acc_continuity.py`: Serialize and restore `HandoffPacket` with `EvidenceItem` trust tiers.
- `prototype/acc.py`: Sync `ACC_VERSION` and docstring with `pyproject.toml`, and delegate `check_fence` to `validate_fence_transition`.
