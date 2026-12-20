"""Command-line entry point for logslice."""

from __future__ import annotations

import argparse
import sys
from typing import Any, Sequence

from . import __version__
from .core import (
    InputError,
    canonical_json,
    filter_records,
    parse_level,
    parse_line,
    parse_timestamp,
    summarize,
)


class UsageError(Exception):
    """Raised when command-line arguments are invalid."""


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise UsageError(message)


def _level_arg(value: str) -> str:
    try:
        return parse_level(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _timestamp_arg(value: str) -> str:
    try:
        parse_timestamp(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(prog="logslice")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--level", type=_level_arg)
    parser.add_argument("--since", type=_timestamp_arg)
    parser.add_argument("--until", type=_timestamp_arg)
    parser.add_argument("--contains")
    parser.add_argument("--summary", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return the process exit status.

    Input is fully parsed before anything is written to stdout, so a bad
    line anywhere in the stream leaves stdout empty.
    """
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except UsageError as exc:
        print(f"{parser.prog}: error: {exc}", file=sys.stderr)
        return 2

    records: list[dict[str, Any]] = []
    for line_no, raw in enumerate(sys.stdin, 1):
        if not raw.strip():
            continue
        try:
            records.append(parse_line(raw, line_no))
        except InputError as exc:
            print(f"{parser.prog}: {exc}", file=sys.stderr)
            return 2

    matched = list(
        filter_records(
            records,
            level=args.level,
            since=args.since,
            until=args.until,
            contains=args.contains,
        )
    )

    if args.summary:
        lines = [canonical_json(summarize(matched))]
    else:
        lines = [canonical_json(record) for record in matched]

    if lines:
        sys.stdout.write("\n".join(lines) + "\n")
    return 0
