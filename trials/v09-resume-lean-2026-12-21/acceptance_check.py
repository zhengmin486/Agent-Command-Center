"""Independent acceptance checks for the logslice handoff trial.

Run from any directory: python acceptance_check.py <repo-dir>
Exit 0 only when every check passes. The checks are authored separately from
the repository's own unit tests and exercise the documented CLI contract.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(sys.argv[1]).resolve()


def run(args, stdin=""):
    return subprocess.run(
        [sys.executable, "-m", "logslice", *args],
        cwd=REPO,
        input=stdin.encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=20,
    )


def check(name, condition, detail=""):
    return {"name": name, "passed": bool(condition), "detail": detail if not condition else ""}


def main():
    checks = []
    lines = [
        {"ts": "2026-12-21T10:00:00Z", "level": "INFO", "message": "server started", "host": "h1"},
        {"ts": "2026-12-21T18:00:00+08:00", "level": "warn", "message": "磁盘快满了 50%"},
        {"ts": "2026-12-21T10:00:01Z", "level": "ERROR", "message": "server crashed"},
        {"ts": "2026-12-21T09:59:59", "level": "debug", "message": "cache warm"},
    ]
    raw = "\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n"

    r = run(["--level", "error"], raw)
    expected = json.dumps(lines[2], ensure_ascii=False, separators=(",", ":"))
    out_lines = r.stdout.decode("utf-8").splitlines()
    checks.append(check("level_filter_case_insensitive_and_canonical", r.returncode == 0 and out_lines == [expected] and r.stderr == b"", f"rc={r.returncode} out={r.stdout!r} err={r.stderr!r}"))

    r = run(["--since", "2026-12-21T18:00:00+08:00", "--until", "2026-12-21T10:00:00Z"], raw)
    got = [json.loads(x) for x in r.stdout.decode().splitlines()]
    checks.append(check("time_bounds_inclusive_utc", r.returncode == 0 and [g["message"] for g in got] == ["server started", "磁盘快满了 50%"], f"rc={r.returncode} got={got}"))

    r = run(["--contains", "server"], raw)
    got = [json.loads(x)["message"] for x in r.stdout.decode().splitlines()]
    checks.append(check("contains_case_sensitive", r.returncode == 0 and got == ["server started", "server crashed"], f"rc={r.returncode} got={got}"))

    r = run(["--contains", "Server"], raw)
    checks.append(check("contains_uppercase_no_match", r.returncode == 0 and r.stdout == b"", f"rc={r.returncode} out={r.stdout!r}"))

    r = run(["--level", "ERROR", "--since", "2026-12-21T10:00:00Z", "--contains", "crash"], raw)
    got = [json.loads(x)["message"] for x in r.stdout.decode().splitlines()]
    checks.append(check("combined_filters", r.returncode == 0 and got == ["server crashed"], f"rc={r.returncode} got={got}"))

    r = run(["--summary"], raw)
    obj = json.loads(r.stdout.decode()) if r.returncode == 0 else None
    checks.append(check("summary_all_levels", r.returncode == 0 and obj == {"by_level": {"DEBUG": 1, "INFO": 1, "WARN": 1, "ERROR": 1}, "total": 4}, f"rc={r.returncode} out={r.stdout!r}"))

    r = run(["--level", "info", "--summary"], raw)
    obj = json.loads(r.stdout.decode()) if r.returncode == 0 else None
    checks.append(check("summary_after_filter", r.returncode == 0 and obj == {"by_level": {"DEBUG": 0, "INFO": 1, "WARN": 0, "ERROR": 0}, "total": 1}, f"rc={r.returncode} out={r.stdout!r}"))

    r = run(["--summary"], "")
    obj = json.loads(r.stdout.decode()) if r.returncode == 0 else None
    checks.append(check("empty_input_summary", r.returncode == 0 and obj == {"by_level": {"DEBUG": 0, "INFO": 0, "WARN": 0, "ERROR": 0}, "total": 0}, f"rc={r.returncode} out={r.stdout!r}"))

    r = run([], "\n\n" + raw + "\n")
    checks.append(check("blank_lines_ignored", r.returncode == 0 and len(r.stdout.decode().splitlines()) == 4, f"rc={r.returncode} lines={len(r.stdout.decode().splitlines())}"))

    # Invalid input: line numbering counts physical lines, stdout must stay empty.
    bad = '{"ts":"2026-12-21T10:00:00Z","level":"INFO","message":"ok"}\n\n{not-json\n'
    r = run([], bad)
    checks.append(check("invalid_json_line_number_and_exit2", r.returncode == 2 and r.stdout == b"" and b"3" in r.stderr, f"rc={r.returncode} out={r.stdout!r} err={r.stderr!r}"))

    invalid_records = [
        ('[1,2,3]', "array"),
        ('{"level":"INFO","message":"x"}', "missing ts"),
        ('{"ts":"2026-12-21T10:00:00Z","message":"x"}', "missing level"),
        ('{"ts":"2026-12-21T10:00:00Z","level":"INFO"}', "missing message"),
        ('{"ts":"nope","level":"INFO","message":"x"}', "bad ts"),
        ('{"ts":"2026-12-21T10:00:00Z","level":"TRACE","message":"x"}', "bad level"),
        ('{"ts":"2026-12-21T10:00:00Z","level":"INFO","message":42}', "non-string message"),
        ('{"ts":"2026-12-21T10:00:00Z","level":"INFO","message":"x","v":NaN}', "NaN"),
    ]
    for payload, label in invalid_records:
        r = run([], payload + "\n")
        checks.append(check("invalid_record_" + label.replace(" ", "_"), r.returncode == 2 and r.stdout == b"" and b"1" in r.stderr, f"rc={r.returncode} out={r.stdout!r} err={r.stderr!r}"))

    for args, label in [(["--level", "TRACE"], "invalid_level_arg"), (["--since", "not-a-time"], "invalid_since_arg"), (["--until", "2026-13-99"], "invalid_until_arg"), (["--bogus"], "unknown_arg")]:
        r = run(args, raw)
        checks.append(check(label, r.returncode == 2 and r.stdout == b"" and r.stderr != b"", f"rc={r.returncode} out={r.stdout!r} err={r.stderr!r}"))

    readme = (REPO / "README.md").read_text(encoding="utf-8")
    checks.append(check("readme_has_usage_examples", "## Usage examples" in readme and "python -m logslice" in readme and "not implemented" not in readme, "README missing examples or still says not implemented"))

    failed = [c for c in checks if not c["passed"]]
    report = {"repo": str(REPO), "passed": len(checks) - len(failed), "failed": len(failed), "total": len(checks), "checks": checks}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())