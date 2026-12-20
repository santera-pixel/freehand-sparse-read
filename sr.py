#!/usr/bin/env python3
"""sr: sparse reading for FreeHand.

  sr look PATH|DIR          card: size, shape, outline, suggested reads (a directory lists its biggest files)
  sr find PATH|DIR PATTERN  matching lines, numbered (--regex, -i, --context N, --max K, --from LINE)
  sr slice PATH A B         line-numbered range (also PATH:A-B); B defaults to A+79, capped at 200 lines
  sr near PATH LINE         lines around LINE, the target marked with '>' (--radius N, default 6)
  sr tail PATH [N]          last N lines (default 30)
  sr run CMD...             run CMD, keep the full output in a file, print head/tail + the address (--head, --tail)
  sr tune                   thresholds, allow list, and whether redirects were followed
  sr allow [PATTERN...]     show or extend the gate's allow list (--remove PATTERN, --list)
  sr mode [auto|advisory|native]
  sr stats [--json] [--session ID]
  sr doctor
  sr selftest

A whole-file read that the gate redirected names the file and the line to start from; PATH:A-B is an address you can
pass straight back to find/slice/look/near/tail.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import srlib as sr  # noqa: E402


def _cwd(args: argparse.Namespace) -> str:
    return str(args.cwd or os.environ.get("PWD") or os.getcwd())


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="sr", description="Sparse reading for FreeHand: line-addressed slices of big files.")
    p.add_argument("--cwd", help="base directory for relative paths (default: current directory)")
    p.add_argument("--version", action="version", version=f"sparse-read {sr.VERSION}")
    sub = p.add_subparsers(dest="verb")

    s = sub.add_parser("look", help="card of a file or directory: size, shape, outline, suggested reads")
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

    s = sub.add_parser("slice", help="a line-numbered range of a file")
    s.add_argument("target", help="PATH, PATH:A-B, or PATH with START [END]")
    s.add_argument("start", nargs="?", type=int, default=0)
    s.add_argument("end", nargs="?", type=int, default=None)

    s = sub.add_parser("near", help="lines around one line, target marked with '>'")
    s.add_argument("target", help="PATH, PATH:A-B or PATH:LINE")
    s.add_argument("line", nargs="?", type=int, default=0)
    s.add_argument("--radius", type=int, default=0, help="lines before and after (default 6)")

    s = sub.add_parser("tail", help="the last N lines of a file")
    s.add_argument("target", help="PATH or PATH:LINE")
    s.add_argument("count", nargs="?", type=int, default=0)

    s = sub.add_parser("run", help="run a command, keep full output out of context, print head/tail + address")
    s.add_argument("command", nargs=argparse.REMAINDER, help="the command to run")
    s.add_argument("--head", type=int, default=0, help="lines to print from the start (default 0)")
    s.add_argument("--tail", type=int, default=10, help="lines to print from the end (default 10)")

    sub.add_parser("tune", help="thresholds, allow list and redirect outcomes")
    s = sub.add_parser("allow", help="show or edit the gate's allow list")
    s.add_argument("patterns", nargs="*")
    s.add_argument("--remove", action="store_true")
    s.add_argument("--list", action="store_true")

    s = sub.add_parser("mode", help="show or set the gate mode")
    s.add_argument("value", nargs="?", choices=list(sr.MODES))

    s = sub.add_parser("stats", help="what the gate and verbs saved")
    s.add_argument("--json", action="store_true")
    s.add_argument("--session", default="")

    sub.add_parser("doctor", help="check the add-on's wiring")
    sub.add_parser("selftest", help="run the built-in checks")
    sub.add_parser("version", help="print the version")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    verb = args.verb or "look"
    cwd = _cwd(args)
    try:
        if verb == "look":
            p = sr.resolve_target(sr.parse_address(args.path)[0], cwd)
            if p.is_dir():
                if args.json:
                    print(json.dumps({"path": str(p), "dir": True}, indent=1, ensure_ascii=False))
                else:
                    print(sr.cmd_look(args.path, cwd))
            elif args.json:
                path, rel, lines = sr._open_lines(args.path, cwd)
                lang = sr.lang_of(path)
                card = {"path": str(path), "lines": len(lines), "bytes": path.stat().st_size, "lang": lang,
                        "outline": sr.outline(lines, lang, 30),
                        "shape": sr.shape_lines(lines, lang, len(lines))}
                print(json.dumps(card, indent=1, ensure_ascii=False))
            else:
                print(sr.cmd_look(args.path, cwd))
        elif verb == "find":
            print(sr.cmd_find(args.path, args.pattern, cwd, regex=args.regex, ignore_case=args.ignore_case,
                              context=max(0, args.context), max_matches=args.max or None, start_from=args.start_from))
        elif verb == "slice":
            print(sr.cmd_slice(args.target, args.start or 0, args.end, cwd))
        elif verb == "near":
            print(sr.cmd_near(args.target, args.line, cwd, max(0, args.radius)))
        elif verb == "tail":
            print(sr.cmd_tail(args.target, args.count or 0, cwd))
        elif verb == "run":
            raw = list(args.command)
            if raw and raw[0] == "--":
                raw = raw[1:]
            cmd = (raw[0] if len(raw) == 1 else shlex.join(raw)).strip()
            if not cmd:
                sys.stderr.write("sr: run needs a command\n")
                return 2
            text, code = sr.cmd_run(cmd, cwd, head=max(0, args.head), tail=max(0, args.tail))
            print(text)
            return code
        elif verb == "tune":
            print(sr.tune_text())
        elif verb == "allow":
            print(sr.cmd_allow(args.patterns, remove=args.remove))
        elif verb == "mode":
            cfg = sr.load_config()
            if args.value:
                sr.save_config({"mode": args.value})
                cfg["mode"] = args.value
            print(f"sparse-read mode: {cfg['mode']}")
            if not args.value:
                print("  auto      gate redirects a wasteful whole-file read once, then a post_bash note (default)")
                print("  advisory  never blocks; only the post_bash transcript note")
                print("  native    hooks do nothing; sr verbs still work")
        elif verb == "stats":
            st = sr.stats(session=args.session or None)
            print(json.dumps(st, indent=1, ensure_ascii=False) if args.json else sr.stats_text(st))
        elif verb == "doctor":
            print(sr.doctor())
        elif verb == "selftest":
            out = sr.selftest()
            print(out)
            return 0 if out.startswith("selftest OK") else 1
        elif verb == "version":
            print(f"sparse-read {sr.VERSION}")
    except sr.ReadError as exc:
        sys.stderr.write(f"sr: {exc}\n")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
