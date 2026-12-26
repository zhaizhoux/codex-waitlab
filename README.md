# codex-waitlab

Replay quiet terminal polls in a Codex JSONL rollout to see how many calls could fit into longer waits.

[![CI](https://github.com/zhaizhoux/codex-waitlab/actions/workflows/ci.yml/badge.svg)](https://github.com/zhaizhoux/codex-waitlab/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/zhaizhoux/codex-waitlab)](https://github.com/zhaizhoux/codex-waitlab/releases/latest)

A build takes a minute. Your agent keeps checking on it. How many of those checks came back with nothing to report? Would waiting 60 seconds help more than waiting 30? This tool tests both choices on the same recorded waits.

- Compare up to 20 wait budgets in one pass through a file or standard input.
- Find the longest uninterrupted streaks by input line number.
- Keep commands, paths, session IDs and terminal output out of reports.
- Get machine-readable results and an optional exit code for long streaks.

## Try it without sharing a session

Run the synthetic demo with [uv](https://docs.astral.sh/uv/).

```sh
uvx --from git+https://github.com/zhaizhoux/codex-waitlab.git@v0.1.0 codex-waitlab --demo
```

Or install once with Python 3.11+ and pipx. The installed program uses only the standard library.

```sh
pipx install git+https://github.com/zhaizhoux/codex-waitlab.git@v0.1.0
```

Actual `codex-waitlab --demo` output

```text
Polls 8 | quiet 6 | progress 1 | exited 1 | unknown 0 | unmatched 0
Quiet streaks 2 | longest 4

Wait budget     Quiet polls     Fewer polls
        10s               3               3
        30s               2               4
        60s               2               4

Longest quiet streaks (input lines)
  1-8  4 polls  20.000s
  11-14  2 polls  10.000s
Replay models quiet polls only. Actual scheduling can differ.
```

The first four five-second waits could fit in one 30-second window. A progress message then breaks the streak. A 60-second budget yields no further reduction here.

## Analyze one rollout

```sh
codex-waitlab rollout.jsonl --budgets 5,15,30,60
codex-waitlab rollout.jsonl --json --fail-over 4
codex-waitlab - --json < rollout.jsonl
```

Choose a local rollout explicitly. The program does not discover sessions, upload logs or change Codex settings. Reports include counts, time measurements and line ranges. Keep the original file private.

| Exit | Meaning |
| --- | --- |
| 0 | Analysis completed within the optional limit. |
| 1 | Unreadable input, invalid JSONL, duplicate live call ID or no Codex response records. |
| 2 | Invalid command-line arguments. |
| 3 | The longest recorded quiet streak exceeded `--fail-over N`. The report is still printed. |

## What counts as quiet?

The reader pairs native `response_item` calls named `write_stdin` with their results by `call_id`. Only calls with empty or omitted `chars` and a numeric `session_id` count as polls. It recognizes the [Codex text header](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/context.rs) with a wall time and process status.

A running process must report the same session, an entirely empty output body and no positive original token count. Even a single space counts as progress. Exits, output, other tools, session switches and conversational messages break streaks. Overlapping polls stand alone. Unrecognized results and missing replies are counted separately. Embedded tool calls inside scripts and other transcript formats are outside this scope.

For each budget the tool groups adjacent quiet waits, in order, until the next whole interval would exceed the budget. Longer intervals stand alone. It preserves observed progress and exit events. JSON `windows` maps budget seconds to modeled quiet poll counts, and `bursts[].wait_us` sums recorded wall times in microseconds.

This is a replay of recorded waits. It cannot predict model behavior, billing, token savings or how a live command would respond to a different schedule. See the upstream discussions of [polling overhead](https://github.com/openai/codex/issues/13733) and [wait duration](https://github.com/openai/codex/issues/57604).

## Development

```sh
python -m unittest discover -s tests -v
python -m codex_waitlab --demo
```

[MIT license](LICENSE)
