import io
import json
import unittest
from collections.abc import Iterator
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from codex_waitlab import analyze
from codex_waitlab.__main__ import demo, main


def item(kind: str, **fields: object) -> str:
    return json.dumps({"type": "response_item", "payload": {"type": kind, **fields}})


def call(key: str, session: int = 7, chars: str = "") -> str:
    return item(
        "function_call",
        call_id=key,
        name="write_stdin",
        arguments=json.dumps({"chars": chars, "session_id": session}),
    )


def answer(key: str, session: int = 7, body: str = "", wait: str = "5.0000") -> str:
    return item(
        "function_call_output",
        call_id=key,
        output=f"Chunk ID: abc\r\nWall time: {wait} seconds\r\n"
        f"Process running with session ID {session}\r\nOriginal token count: 0\r\nOutput:\r\n{body}",
    )


def polls(*waits: int) -> Iterator[str]:
    for n, wait in enumerate(waits):
        yield call(str(n))
        yield answer(str(n), wait=str(wait))


class AuditTests(unittest.TestCase):
    def test_demo(self) -> None:
        r = analyze(demo())
        self.assertEqual((r.polls, r.quiet, r.exited, r.progress), (8, 6, 1, 1))
        self.assertEqual(r.windows, {10: 3, 30: 2, 60: 2})
        self.assertEqual(
            [(b.first_line, b.last_line) for b in r.bursts], [(1, 8), (11, 14)]
        )

    def test_repacking_keeps_order(self) -> None:
        r = analyze(polls(7, 4, 6, 3), [10, 11, 20])
        self.assertEqual(r.windows, {10: 3, 11: 2, 20: 1})

    def test_real_durations_override_requested_yield(self) -> None:
        a = item(
            "function_call",
            call_id="p",
            name="write_stdin",
            arguments={"session_id": "7", "yield_time_ms": 50000},
        )
        data = [a, answer("p", wait="0.0001"), call("q"), answer("q", wait="9.9999")]
        self.assertEqual(analyze(data).windows[10], 1)
        data[-1] = answer("q", wait="9.999901")
        self.assertEqual(analyze(data).windows[10], 2)

    def test_oversize_wait_stands_alone(self) -> None:
        self.assertEqual(analyze(polls(2, 12, 3, 4), [10]).windows, {10: 3})

    def test_session_changes(self) -> None:
        r = analyze([call("p"), answer("p"), call("q", 8), answer("q", 8)])
        self.assertEqual((r.longest, r.quiet), (1, 2))

    def test_bad_session_does_not_count(self) -> None:
        r = analyze([call("p"), answer("p", 8)])
        self.assertEqual((r.quiet, r.unknown), (0, 1))

    def test_command_input_is_not_a_poll(self) -> None:
        r = analyze([call("p", chars=" "), answer("p")])
        self.assertEqual(r.polls, 0)

    def test_whitespace_is_visible(self) -> None:
        r = analyze([call("p"), answer("p", body="\n")])
        self.assertEqual(r.progress, 1)

    def test_token_hint_blocks_empty_classification(self) -> None:
        r = analyze([call("p"), answer("p").replace("count: 0", "count: 250")])
        self.assertEqual(r.progress, 1)

    def test_late_results_and_overlap(self) -> None:
        r = analyze(
            [call("a"), call("b"), answer("b"), answer("a"), call("c"), answer("c")]
        )
        self.assertEqual((r.longest, r.quiet, r.unmatched), (1, 3, 0))

    def test_other_tool_still_running(self) -> None:
        extra = item("function_call", name="exec_command", call_id="build")
        r = analyze(
            [
                extra,
                *polls(1, 1),
                item("function_call_output", call_id="build"),
                *polls(2, 2),
            ]
        )
        self.assertEqual([b.polls for b in r.bursts], [1, 1, 2])

    def test_boundaries(self) -> None:
        for event in [
            item("message"),
            item("custom_tool_call"),
            json.dumps({"type": "event_msg", "payload": {"type": "user_message"}}),
            json.dumps({"type": "compacted", "payload": {}}),
            json.dumps({"type": "session_meta", "payload": {}}),
        ]:
            with self.subTest(event=event):
                self.assertEqual(analyze([*polls(2), event, *polls(2)]).longest, 1)

    def test_bookkeeping_is_ignored(self) -> None:
        usage = json.dumps({"type": "event_msg", "payload": {"type": "token_count"}})
        self.assertEqual(
            analyze([*polls(2), usage, item("reasoning"), *polls(2)]).longest, 2
        )

    def test_cutoff_and_unknown_results(self) -> None:
        r = analyze(
            [
                call("a"),
                item("function_call_output", call_id="a", output="bad"),
                call("b"),
            ]
        )
        self.assertEqual((r.polls, r.quiet, r.unknown, r.unmatched), (2, 0, 1, 1))

    def test_bad_arguments_are_excluded(self) -> None:
        for args in ("broken", None, {}, {"session_id": True}, {"session_id": "1.3"}):
            data = [
                item("function_call", call_id="x", name="write_stdin", arguments=args)
            ]
            self.assertEqual(analyze(data).polls, 0)

    def test_reject_duplicate_pending_call(self) -> None:
        with self.assertRaisesRegex(ValueError, "line 2"):
            analyze([call("p"), call("p")])

    def test_no_matching_records(self) -> None:
        with self.assertRaisesRegex(ValueError, "no Codex"):
            analyze([])

    def test_invalid_budgets(self) -> None:
        for budgets in [[], [0], [-1]]:
            with self.assertRaises(ValueError):
                analyze(demo(), budgets)


class CommandTests(unittest.TestCase):
    def invoke(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(args)
        return code, out.getvalue(), err.getvalue()

    def test_gate_boundary(self) -> None:
        self.assertEqual(self.invoke("--demo", "--fail-over", "4")[0], 0)
        self.assertEqual(self.invoke("--demo", "--fail-over", "3")[0], 3)

    def test_stdin(self) -> None:
        with patch("sys.stdin", io.StringIO("\ufeff" + "\n".join(demo()))):
            code, out, err = self.invoke("-", "--json", "--budgets", "5,50")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["windows"], {"5": 6, "50": 2})

    def test_no_log_content_in_report(self) -> None:
        with TemporaryDirectory() as root:
            path = Path(root) / "private.jsonl"
            path.write_text(
                "\n".join(
                    [call("hidden-ID"), answer("hidden-ID", body="private output")]
                ),
                encoding="utf8",
            )
            for args in [[], ["--json"]]:
                code, out, err = self.invoke(str(path), *args)
                self.assertEqual((code, err), (0, ""))
                self.assertNotIn("private", out)
                self.assertNotIn("hidden-ID", out)

    def test_broken_json_does_not_leak(self) -> None:
        with patch(
            "sys.stdin", io.StringIO(item("message") + "\n" + "private incomplete")
        ):
            code, out, err = self.invoke("-")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("line 2", err)
        self.assertNotIn("private", err)

    def test_missing_file(self) -> None:
        with TemporaryDirectory() as root:
            code, out, err = self.invoke(str(Path(root) / "private"))
        self.assertEqual((code, out), (1, ""))
        self.assertNotIn("private", err)

    def test_bad_options(self) -> None:
        for args in [
            [],
            ["--demo", "-"],
            ["--demo", "--budgets", "0"],
            ["--demo", "--budgets", "bad"],
            ["--demo", "--fail-over", "-1"],
        ]:
            with self.assertRaises(SystemExit) as error:
                self.invoke(*args)
            self.assertEqual(error.exception.code, 2)
