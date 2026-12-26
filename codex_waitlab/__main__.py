"""Command line interface for codex-waitlab."""

import argparse
import json
import sys
from collections.abc import Iterator, Sequence
from dataclasses import asdict
from pathlib import Path

from .audit import Report, analyze


def demo() -> Iterator[str]:
    """A build emits one progress line, then exits after two more waits."""
    for n, body in enumerate(["", "", "", "", "building", "", "", None]):
        args = {"session_id": 12, "chars": ""}
        state = (
            "Process exited with code 0"
            if body is None
            else "Process running with session ID 12"
        )
        output = f"Wall time: 5.0000 seconds\n{state}\nOutput:\n{body or ''}"
        for kind, fields in [
            ("function_call", {"name": "write_stdin", "arguments": json.dumps(args)}),
            ("function_call_output", {"output": output}),
        ]:
            payload = {"type": kind, "call_id": str(n), **fields}
            yield json.dumps({"type": "response_item", "payload": payload})


def budgets(text: str) -> list[int]:
    try:
        values = sorted({int(x) for x in text.split(",")})
    except ValueError:
        values = []
    if not values or values[0] < 1 or values[-1] > 86400 or len(values) > 20:
        raise argparse.ArgumentTypeError("use 1-20 windows from 1 to 86400 seconds")
    return values


def table(report: Report) -> str:
    rows = [
        f"Polls {report.polls} | quiet {report.quiet} | progress {report.progress}"
        f" | exited {report.exited} | unknown {report.unknown}"
        f" | unmatched {report.unmatched}",
        f"Quiet streaks {len(report.bursts)} | longest {report.longest}",
        "",
        "Wait budget     Quiet polls     Fewer polls",
    ]
    for seconds, count in report.windows.items():
        rows.append(f"{seconds:>10}s{count:>16}{report.quiet - count:>16}")
    if report.bursts:
        rows.extend(["", "Longest quiet streaks (input lines)"])
        for b in sorted(report.bursts, key=lambda b: -b.polls)[:5]:
            rows.append(
                f"  {b.first_line}-{b.last_line}  {b.polls} polls  "
                f"{b.wait_us / 1_000_000:.3f}s"
            )
    rows.append("Replay models quiet polls only. Actual scheduling can differ.")
    return "\n".join(rows)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="codex-waitlab", description="Replay quiet waits in a Codex rollout."
    )
    parser.add_argument("file", nargs="?", help="one JSONL file or - for stdin")
    parser.add_argument("--demo", action="store_true", help="use a synthetic rollout")
    parser.add_argument("--json", action="store_true", help="emit a JSON report")
    parser.add_argument(
        "--budgets", type=budgets, default="10,30,60", help="wait windows in seconds"
    )
    parser.add_argument(
        "--fail-over", type=int, metavar="N", help="exit 3 for a streak longer than N"
    )
    parser.add_argument("--version", action="version", version="%(prog)s 0.1.0")
    args = parser.parse_args(argv)
    if args.demo == (args.file is not None):
        parser.error("provide one file, - or --demo")
    if args.fail_over is not None and args.fail_over < 0:
        parser.error("--fail-over must be nonnegative")
    try:
        if args.demo:
            report = analyze(demo(), args.budgets)
        elif args.file == "-":
            report = analyze(sys.stdin, args.budgets)
        else:
            with Path(args.file).open(encoding="utf-8-sig") as stream:
                report = analyze(stream, args.budgets)
    except (OSError, UnicodeError):
        print("Cannot read input as UTF-8 JSONL.", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({**asdict(report), "longest": report.longest}))
    else:
        print(table(report))
    if args.fail_over is not None and report.longest > args.fail_over:
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
