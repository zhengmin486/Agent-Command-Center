# Contributing to Agent Command Center

## 1. Environment & Dependencies

Core `prototype/acc.py` uses **Python standard library only** (`requires-python = ">=3.10"`). Keep the core kernel dependency-free unless there is an explicit architectural decision recorded in `docs/DECISIONS.md`.

Optional extras (declared in `pyproject.toml` and `prototype/requirements*.txt`):
- `mcp`: MCP integration (`mcp>=2.4,<3`)
- `desktop`: Windows desktop automation (`pywinauto`, `Pillow`, `pywin32`)

## 2. Running Tests

Run the full `unittest` suite from `prototype/`:

```bash
cd prototype
python -m unittest discover -s . -p "test_acc*.py" -v
```

Run a single test file:

```bash
cd prototype
python -m unittest test_acc_v22_acp_grant_jobs.py -v
```

## 3. Code Style & Linting

Baseline rules are configured in `pyproject.toml` under `[tool.ruff]`:

```bash
ruff check prototype
```

Formatting conventions are enforced via `.editorconfig` (UTF-8, LF for code/docs, CRLF for Windows `.cmd`/`.ps1` wrappers).

## 4. Pull Request Guidelines

- Branch from `main`; do not commit directly to `main`.
- Keep PRs focused on a single cohesive change.
- **Never commit** local runtime state (`.acc/`, `trials/`, screenshots, tokens, or `__pycache__/`).
- Include corresponding `test_acc*.py` coverage for state transitions, permission boundaries, and takeover/grant invariants.
- When bumping a release version, keep `pyproject.toml`, `prototype/acc.py` (`ACC_VERSION`), and the top docstring in sync.

## 5. Planned Structural Improvements

See `docs/ENGINEERING_REVIEW_V1221.md` for the concrete backlog:
1. Sync `prototype/acc.py` docstring (`ACC v0.9`) and `ACC_VERSION` (`"1.22"`) with `v1.22.1`.
2. Make `prototype/acc_acp.py` `_permission_outcome` fail closed when option `kind` prefixes do not match.
3. Incrementally split `prototype/acc.py` (5,812 lines) into a `src/acc/` package layout to remove `sys.path` injection in entrypoints and tests.
4. Remove the stale branch `chore/add-ci-workflow` (still pointing to `v1.20` with no workflow file).
