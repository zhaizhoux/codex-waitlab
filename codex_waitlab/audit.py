"""Pair native Codex terminal calls with results and model quiet wait windows."""

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

_HEADER = re.compile(
    r"(?:Chunk ID: [^\n]+\n)?"
    r"Wall time: (\d{1,9})(?:\.(\d{1,6}))? seconds\n"
    r"(?:Process running with session ID (\d+)|Process exited with code -?\d+)\n"
    r"(?:Original token count: (\d+)\n)?Output:(?:\n|\Z)"
)
_US = 1_000_000


@dataclass
class Burst:
    first_line: int
    last_line: int
    polls: int = 0
    wait_us: int = 0


@dataclass
class Report:
    polls: int = 0
    quiet: int = 0
    progress: int = 0
    exited: int = 0
    unknown: int = 0
    unmatched: int = 0
    bursts: list[Burst] = field(default_factory=list)
    windows: dict[int, int] = field(default_factory=dict)

    @property
    def longest(self) -> int:
        return max((b.polls for b in self.bursts), default=0)


class _Recorder:
    def __init__(self, seconds: Iterable[int]):
        self.report = Report(windows=dict.fromkeys(seconds, 0))
        if not self.report.windows or any(
            type(s) is not int or s < 1 for s in self.report.windows
        ):
            raise ValueError("expected positive whole seconds")
        self.used: dict[int, int] = {}
        self.previous: str | None = None
        self.pending: dict[str, tuple[str, int]] = {}
        self.other_calls: set[str] = set()
        self.solo: str | None = None

    def barrier(self) -> None:
        self.previous = None
        self.solo = None

    def reset(self) -> None:
        self.barrier()
        self.report.unmatched += len(self.pending)
        self.pending.clear()
        self.other_calls.clear()

    def start(self, call: dict[str, object], line: int) -> None:
        if self.pending:
            self.barrier()
        key = call.get("call_id")
        if not isinstance(key, str) or not key:
            self.barrier()
            return
        if key in self.pending or key in self.other_calls:
            raise ValueError(f"duplicate pending call ID at line {line}")
        self.other_calls.add(key)
        if call.get("name") != "write_stdin":
            self.barrier()
            return
        args = call.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except (ValueError, RecursionError):
                args = None
        if not isinstance(args, dict) or args.get("chars", "") != "":
            self.barrier()
            return
        session = args.get("session_id")
        if type(session) not in (str, int) or not re.fullmatch(r"[0-9]+", str(session)):
            self.barrier()
            return
        self.other_calls.remove(key)
        if not self.pending and not self.other_calls:
            self.solo = key
        self.report.polls += 1
        self.pending[key] = (str(session), line)

    def finish(self, result: dict[str, object], line: int) -> None:
        key = result.get("call_id")
        if not isinstance(key, str):
            self.barrier()
            return
        self.other_calls.discard(key)
        if key not in self.pending:
            self.barrier()
            return
        session, start = self.pending.pop(key)
        solo = key == self.solo
        self.solo = None
        output = result.get("output")
        text = output.replace("\r\n", "\n") if isinstance(output, str) else ""
        header = _HEADER.match(text)
        if not header or header[3] not in (session, None):
            self.report.unknown += 1
        elif header[3] is None:
            self.report.exited += 1
        elif header.end() != len(text) or header[4] not in (None, "0"):
            self.report.progress += 1
        else:
            duration = int(header[1]) * _US + int((header[2] or "").ljust(6, "0"))
            self.record_quiet(session, start, line, duration)
            if solo:
                return
        self.barrier()

    def record_quiet(self, session: str, start: int, end: int, duration: int) -> None:
        if session != self.previous:
            self.report.bursts.append(Burst(start, end))
            self.used.clear()
        self.previous = session
        burst = self.report.bursts[-1]
        burst.polls += 1
        burst.last_line = end
        burst.wait_us += duration
        self.report.quiet += 1
        # Pack whole intervals in order. A wait longer than the budget stands alone.
        for budget in self.report.windows:
            if budget not in self.used or self.used[budget] + duration > budget * _US:
                self.report.windows[budget] += 1
                self.used[budget] = 0
            self.used[budget] += duration


def analyze(lines: Iterable[str], seconds: Iterable[int] = (10, 30, 60)) -> Report:
    """Scan one JSONL stream. Reports store counts, durations and line numbers."""
    recorder = _Recorder(seconds)
    recognized = False
    for number, raw in enumerate(lines, 1):
        if not raw.strip():
            continue
        try:
            row = json.loads(raw.removeprefix("\ufeff") if number == 1 else raw)
        except (ValueError, RecursionError):
            raise ValueError(f"invalid JSON at line {number}") from None
        if not isinstance(row, dict) or not isinstance(row.get("payload"), dict):
            raise ValueError(f"expected a Codex record at line {number}")
        item = row["payload"]
        kind = item.get("type")
        if row.get("type") in ("session_meta", "compacted"):
            recorder.reset()
        elif row.get("type") == "event_msg":
            if kind in (
                "user_message",
                "task_started",
                "task_complete",
                "turn_aborted",
            ):
                recorder.reset()
            elif kind == "agent_message":
                recorder.barrier()
        elif row.get("type") == "response_item":
            recognized = True
            if kind == "function_call":
                recorder.start(item, number)
            elif kind == "function_call_output":
                recorder.finish(item, number)
            elif kind != "reasoning":
                recorder.barrier()
    if not recognized:
        raise ValueError("no Codex response_item records found")
    recorder.reset()
    return recorder.report
