# Engineering Review Notes (`v1.22.1`)

Reviewed baseline: `zhengmin486/Agent-Command-Center` `main` at `dab2f8067606ab21a91453e365bf5259b6a7f421` (`v1.22.1`).

## What Is Already Strong

- **Zero-dependency stdlib core**: `prototype/acc.py` imports only Python stdlib modules; optional integrations (`mcp`, `pywinauto`, `Pillow`, `pywin32`) are cleanly separated.
- **Clean library vs. CLI boundary**: `parse_iso_dt` and `check_fence` raise `ValueError`, converted to `die()` inside `main()`, preventing `SystemExit` leaks in library callers.
- **Defensive ACP & subprocess handling**: Both `subprocess.Popen` calls in `prototype/acc_acp.py` use list argv (no `shell=True`). `_scope_check` checks `denied_paths` before `allowed_paths`; `_terminal_create` re-checks `execute`/`other` allowance and `cwd` scope; `edit` without a path is denied with `path_required`.
- **Takeover expiry fix**: `request_takeover` in `prototype/acc_takeover.py` clears expired `approved` records (`latest = None`) and re-issues `pending`, avoiding the prior deadlock.
- **Broad regression test suite**: 29 `test_acc*.py` files using stdlib `unittest`.

## Actionable Findings & Suggested Patches

### 1. Fail-closed option selection in `prototype/acc_acp.py` (`_permission_outcome`, L484–490)

Currently, when no option `kind` starts with `allow` or `reject`, the code falls back to `options[0]` (when `allowed=True`) or `options[-1]` (when `allowed=False`). If an external ACP agent returns unexpected option ordering or non-standard prefixes, the fallback can pick the wrong action.

Recommended change (existing code already returns `{"outcome": "cancelled"}` when `chosen is None`):

```diff
-        if chosen is None and options:
-            chosen = options[0] if allowed else options[-1]
+        if chosen is None and allowed:
+            allowed, reason = False, "option_unmatched"
+            self._deny_scope("permission:" + kind, path or "", reason)
```

### 2. Version identifier drift in `prototype/acc.py`

- Top module docstring still reads `ACC v0.9`.
- Line 56 sets `ACC_VERSION = "1.22"` instead of `"1.22.1"`.

Sync both values (and ideally source version from one constant or `importlib.metadata` once packaged).

### 3. Monolithic `prototype/acc.py` (5,812 lines / 310,997 B)

Current flat layout forces:
- Root `acc.py` to mutate `sys.path` and invoke `runpy.run_path`.
- Test files (e.g., `test_acc_v22_acp_grant_jobs.py`) to manually insert `HERE` into `sys.path` with `# noqa: E402`.

Suggested incremental migration (preserving CLI compatibility):
1. Move domain modules into `src/acc/` (starting with pure helpers, storage/schema, `fence`, `takeover`, `grants`, `acp`).
2. Keep `prototype/acc.py` and root `acc.py` as thin shims during transition.
3. Add `[build-system]` and `[project.scripts]` (`acc = "acc.cli:main"`) in `pyproject.toml`.
4. Migrate tests to `tests/` importing directly from `acc`.

### 4. Repository cleanup

- Delete the stale branch `chore/add-ci-workflow` (points to `v1.20` with no `.github/` workflow).
