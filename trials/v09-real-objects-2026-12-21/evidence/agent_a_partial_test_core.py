import unittest
from datetime import timezone

from logslice.core import (
    LEVELS,
    InputError,
    canonical_json,
    filter_records,
    parse_line,
    parse_level,
    parse_timestamp,
    summarize,
)


def record(ts, level, message, **extra):
    return {"ts": ts, "level": level, "message": message, **extra}


class TimestampTests(unittest.TestCase):
    def test_z_offset_and_naive_denote_the_same_instant(self):
        utc = parse_timestamp("2026-12-21T10:00:00Z")
        self.assertEqual(utc, parse_timestamp("2026-12-21T18:00:00+08:00"))
        self.assertEqual(utc, parse_timestamp("2026-12-21T10:00:00"))
        self.assertEqual(utc.tzinfo, timezone.utc)

    def test_fractional_seconds_and_lowercase_z(self):
        self.assertEqual(
            parse_timestamp("2026-12-21T10:00:00.500z"),
            parse_timestamp("2026-12-21T18:00:00.500+08:00"),
        )

    def test_invalid_values_raise_value_error(self):
        for value in ("", "   ", "not-a-time", "2026-13-45T99:00:00Z", 123, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_timestamp(value)


class LevelTests(unittest.TestCase):
    def test_case_insensitive_normalization(self):
        self.assertEqual(parse_level("info"), "INFO")
        self.assertEqual(parse_level("Warn"), "WARN")
        self.assertEqual(parse_level("ERROR"), "ERROR")

    def test_unknown_levels_raise_value_error(self):
        for value in ("TRACE", " info ", "", 3, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_level(value)


class ParseLineTests(unittest.TestCase):
    def test_valid_line_keeps_key_order_and_extra_fields(self):
        raw = '{"message":"你好","level":"info","ts":"2026-12-21T10:00:00Z","host":"h1"}'
        parsed = parse_line(raw, 1)
        self.assertEqual(list(parsed), ["message", "level", "ts", "host"])
        self.assertEqual(parsed["host"], "h1")

    def test_invalid_lines_report_the_input_line_number(self):
        cases = [
            "{not json",
            "[1, 2, 3]",
            '"a string"',
            '{"level":"INFO","message":"x"}',
            '{"ts":"2026-12-21T10:00:00Z","message":"x"}',
            '{"ts":"2026-12-21T10:00:00Z","level":"INFO"}',
            '{"ts":"nope","level":"INFO","message":"x"}',
            '{"ts":123,"level":"INFO","message":"x"}',
            '{"ts":"2026-12-21T10:00:00Z","level":"TRACE","message":"x"}',
            '{"ts":"2026-12-21T10:00:00Z","level":"INFO","message":42}',
            '{"ts":"2026-12-21T10:00:00Z","level":"INFO","message":"x","x":NaN}',
        ]
        for raw in cases:
            with self.subTest(raw=raw), self.assertRaises(InputError) as caught:
                parse_line(raw, 7)
            self.assertEqual(caught.exception.line, 7)
            self.assertIn("line 7", str(caught.exception))


class FilterTests(unittest.TestCase):
    def setUp(self):
        self.records = [
            record("2026-12-21T10:00:00Z", "INFO", "server started"),
            record("2026-12-21T18:00:00+08:00", "warn", "disk almost full"),
            record("2026-12-21T10:00:01Z", "error", "server crashed"),
            record("2026-12-21T09:59:59", "DEBUG", "cache warm"),
        ]

    def test_filter_by_level_is_case_insensitive(self):
        result = list(filter_records(self.records, level="info"))
        self.assertEqual(result, [self.records[0]])
        self.assertIs(result[0], self.records[0])

    def test_time_bounds_are_inclusive_and_normalized_to_utc(self):
        result = list(
            filter_records(
                self.records,
                since="2026-12-21T18:00:00+08:00",
                until="2026-12-21T10:00:00Z",
            )
        )
        self.assertEqual(result, [self.records[0], self.records[1]])

    def test_naive_bounds_are_treated_as_utc(self):
        result = list(
            filter_records(
                self.records,
                since="2026-12-21T09:59:59",
                until="2026-12-21T10:00:00",
            )
        )
        self.assertEqual(result, [self.records[0], self.records[3]])

    def test_contains_is_case_sensitive(self):
        self.assertEqual(
            list(filter_records(self.records, contains="server")),
            [self.records[0], self.records[2]],
        )
        self.assertEqual(list(filter_records(self.records, contains="Server")), [])

    def test_all_filters_are_applied_together(self):
        result = list(
            filter_records(
                self.records,
                level="ERROR",
                since="2026-12-21T10:00:00Z",
                contains="crash",
            )
        )
        self.assertEqual(result, [self.records[2]])

    def test_no_filters_returns_every_record(self):
        self.assertEqual(list(filter_records(self.records)), self.records)

    def test_unknown_filter_level_raises(self):
        with self.assertRaises(ValueError):
            list(filter_records(self.records, level="TRACE"))


class SummaryTests(unittest.TestCase):
    def test_all_levels_present_and_total_counts_matches(self):
        records = [
            record("2026-12-21T10:00:00Z", "info", "a"),
            record("2026-12-21T10:00:01Z", "INFO", "b"),
            record("2026-12-21T10:00:02Z", "error", "c"),
            record("2026-12-21T10:00:03Z", "DEBUG", "d"),
        ]
        self.assertEqual(
            summarize(records),
            {
                "by_level": {"DEBUG": 1, "INFO": 2, "WARN": 0, "ERROR": 1},
                "total": 4,
            },
        )

    def test_empty_summary_still_has_all_levels(self):
        self.assertEqual(
            summarize([]),
            {
                "by_level": {level: 0 for level in LEVELS},
                "total": 0,
            },
        )


class CanonicalJsonTests(unittest.TestCase):
    def test_compact_separators_and_unicode(self):
        self.assertEqual(canonical_json({"b": 1, "a": "中文"}), '{"b":1,"a":"中文"}')


if __name__ == "__main__":
    unittest.main()
