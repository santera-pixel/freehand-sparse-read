#!/usr/bin/env python3
"""sr: sparse reading for FreeHand.

  sr look PATH|DIR          card: size, shape, outline, coverage this session, suggested reads
  sr map PATH               one-screen profile: jsonl fields, csv columns, json keys, log levels/templates
  sr find PATH|DIR PATTERN  matching lines, numbered (--regex, -i, --context N, --max K, --from LINE)
  sr slice PATH A B         line-numbered range (also PATH:A-B); B defaults to A+79, capped at 200 lines
  sr near PATH LINE         lines around LINE, the target marked with '>' (--radius N, default 6)
  sr tail PATH [N]          last N lines (default 30)
  sr run CMD...             run CMD, keep the full output in a file, print head/tail + the address
                            (--head N, --tail N, --timeout SECONDS; default timeout 300 s, 0 = no limit)
  sr tune                   thresholds, allow list, and whether redirects were followed
  sr allow [PATTERN...]     show or extend the gate's allow list (--remove PATTERN)
  sr mode [auto|advisory|native]
  sr stats [--json] [--session ID]
  sr why [--json]           this session's last gate/nudge decisions and the lines read so far
  sr doctor [--bench]       check the wiring; --bench measures gate and hook latency
  sr selftest
  sr version

Every read verb takes --json and prints the same result as machine-readable JSON.
Exit codes: 0 ok; 1 internal error; 2 usage error, not found, bad pattern. `sr run` returns CMD's own exit code
(124 when it timed out). Inside a FreeHand session sr records which line ranges it has shown you ("coverage")
and `sr look` prints them, so you can skip what is already in context.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
from pathlib import Path

NL = chr(10)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import srlib as sr  # noqa: E402

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding='utf-8', errors='replace')
    except Exception:  # noqa: BLE001 - e.g. a stream without reconfigure()
        pass


def _cwd(args: argparse.Namespace) -> str:
    return str(args.cwd or os.getcwd())


def _out(data: dict, as_json: bool, text: str) -> None:
    if as_json:
        print(json.dumps(data, indent=1, ensure_ascii=False))
    else:
        print(text)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="sr", description="Sparse reading for FreeHand: line-addressed slices of big files.")
    p.add_argument("--cwd", help="base directory for relative paths (default: current directory)")
    p.add_argument("--version", action="version", version=f"sparse-read {sr.VERSION}")
    sub = p.add_subparsers(dest="verb")

    s = sub.add_parser("look", help="card of a file or directory: size, shape, outline, coverage, suggested reads")
    s.add_argument("path")
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("map", help="one-screen profile of a data file: fields/columns, types, samples, levels")
    s.add_argument("path")
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("find", help="matching lines with line numbers (a directory searches every text file)")
    s.add_argument("path")
    s.add_argument("pattern")
    s.add_argument("--regex", action="store_true", help="PATTERN is a regular expression (default: literal)")
    s.add_argument("-i", "--ignore-case", action="store_true")
    s.add_argument("-C", "--context", type=int, default=0, help="lines of context around a match (default 0)")
    s.add_argument("--max", type=int, default=0, help="maximum matches to show")
    s.add_argument("--from", dest="start_from", type=int, default=0, help="start searching at this line")
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("slice", help="a line-numbered range of a file")
    s.add_argument("target", help="PATH, PATH:A-B, or PATH with START [END]")
    s.add_argument("start", nargs="?", type=int, default=0)
    s.add_argument("end", nargs="?", type=int, default=None)
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("near", help="lines around one line, target marked with '>'")
    s.add_argument("target", help="PATH, PATH:A-B or PATH:LINE")
    s.add_argument("line", nargs="?", type=int, default=0)
    s.add_argument("--radius", type=int, default=0, help="lines before and after (default 6)")
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("tail", help="the last N lines of a file")
    s.add_argument("target", help="PATH or PATH:LINE")
    s.add_argument("count", nargs="?", type=int, default=0)
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("run", help="run a command, keep full output out of context, print head/tail + address")
    s.add_argument("command", nargs=argparse.REMAINDER, help="the command to run")
    s.add_argument("--head", type=int, default=0, help="lines to print from the start (default 0)")
    s.add_argument("--tail", type=int, default=10, help="lines to print from the end (default 10)")
    s.add_argument("--timeout", type=float, default=None, help="seconds before CMD is killed (default 300, 0 = none)")
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("tune", help="thresholds, allow list and redirect outcomes")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("allow", help="show or edit the gate's allow list")
    s.add_argument("patterns", nargs="*")
    s.add_argument("--remove", action="store_true")
    s.add_argument("--list", action="store_true")

    s = sub.add_parser("mode", help="show or set the gate mode")
    s.add_argument("value", nargs="?", choices=list(sr.MODES))
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("stats", help="what the gate and verbs saved")
    s.add_argument("--json", action="store_true")
    s.add_argument("--session", default="")

    s = sub.add_parser("why", help="this session's last gate/nudge decisions and lines read so far")
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("doctor", help="check the add-on's wiring")
    s.add_argument("--bench", action="store_true", help="also measure gate and hook latency")
    sub.add_parser("selftest", help="run the built-in smoke checks")
    sub.add_parser("version", help="print the version")
    return p


def _run(verb: str, args: argparse.Namespace, cwd: str) -> int:
    if verb == "look":
        text, data = sr.look_data(args.path, cwd)
        _out(data, args.json, text)
    elif verb == "map":
        text, data = sr.map_data(args.path, cwd)
        _out(data, args.json, text)
    elif verb == "find":
        text, data = sr.find_data(args.path, args.pattern, cwd, regex=args.regex, ignore_case=args.ignore_case,
                                  context=max(0, args.context), max_matches=args.max or None,
                                  start_from=args.start_from)
        _out(data, args.json, text)
    elif verb == "slice":
        text, data = sr.slice_data(args.target, args.start or 0, args.end, cwd)
        _out(data, args.json, text)
    elif verb == "near":
        text, data = sr.near_data(args.target, args.line, cwd, max(0, args.radius))
        _out(data, args.json, text)
    elif verb == "tail":
        text, data = sr.tail_data(args.target, args.count or 0, cwd)
        _out(data, args.json, text)
    elif verb == "run":
        raw = list(args.command)
        if raw and raw[0] == "--":
            raw = raw[1:]
        cmd = (raw[0] if len(raw) == 1 else shlex.join(raw)).strip()
        if not cmd:
            sys.stderr.write("sr: run needs a command" + NL)
            return 2
        text, code, data = sr.run_data(cmd, cwd, head=max(0, args.head), tail=max(0, args.tail),
                                       timeout=args.timeout)
        if args.json:
            print(json.dumps({**data, "text": text}, indent=1, ensure_ascii=False))
        else:
            print(text)
        return code
    elif verb == "tune":
        _out(sr.tune_data(), args.json, sr.tune_text())
    elif verb == "allow":
        print(sr.cmd_allow(args.patterns, remove=args.remove))
    elif verb == "mode":
        cfg = sr.load_config()
        if args.value:
            sr.save_config({"mode": args.value})
            cfg["mode"] = args.value
        if args.json:
            print(json.dumps({"verb": "mode", "mode": cfg["mode"], "gate": cfg.get("gate")}, indent=1))
        else:
            print(f"sparse-read mode: {cfg['mode']}")
            if not args.value:
                print("  auto      gate redirects a wasteful whole-file read once, then a post_bash note (default)")
                print("  advisory  never blocks; only the post_bash transcript note")
                print("  native    hooks do nothing; sr verbs still work")
    elif verb == "stats":
        st = sr.stats(session=args.session or None)
        if args.json:
            print(json.dumps(st, indent=1, ensure_ascii=False))
        else:
            print(sr.stats_text(st))
    elif verb == "why":
        text, data = sr.why_data(cwd)
        _out(data, args.json, text)
    elif verb == "doctor":
        print(sr.doctor(bench=args.bench))
    elif verb == "selftest":
        out = sr.selftest()
        print(out)
        return 0 if out.startswith("selftest OK") else 1
    elif verb == "version":
        print(f"sparse-read {sr.version()}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    verb = args.verb or "look"
    cwd = _cwd(args)
    try:
        return _run(verb, args, cwd)
    except sr.ReadError as exc:
        sys.stderr.write(f"sr: {exc}" + NL)
        return 2
    except BrokenPipeError:
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001 - last-resort guard: a report, not a traceback
        sys.stderr.write(f"sr: internal error: {exc!r}" + NL)
        return 1


if __name__ == "__main__":
    sys.exit(main())
