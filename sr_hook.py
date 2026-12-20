#!/usr/bin/env python3
"""sparse-read hooks: `python sr_hook.py pre_bash|post_bash`.

stdin: the harness's JSON event {"event", "session", "cwd", ...}; pre_bash adds "command", post_bash adds
"exit_code"/"duration_s".  pre_bash: exit 3 with the directive on stderr refuses the command (the harness returns
that text to the model).  post_bash: appends one [sparse-read] note to the session transcript when the output was
large.  The hook fails open: any import error, parse error or exception exits 0 so a broken add-on can never block
or fail a command.  Only a directive produced by srlib.gate_decision() itself is ever turned into a refusal.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def _payload() -> dict:
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", "replace").strip()
        data = json.loads(raw) if raw else {}
    except BaseException:  # noqa: BLE001 - unreadable stdin means nothing to do
        data = {}
    return data if isinstance(data, dict) else {}


def main() -> int:
    try:
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:  # noqa: BLE001 - streams without reconfigure()
        pass
    try:
        event = sys.argv[1] if len(sys.argv) > 1 else "post_bash"
        payload = _payload()
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import srlib as sr  # imported late and inside the guard: a SyntaxError here must NOT block bash
    except BaseException:  # noqa: BLE001
        return 0
    try:
        if event == "pre_bash":
            reason = sr.gate_decision(payload)
            if isinstance(reason, str) and reason.strip():
                sys.stderr.write(reason if reason.endswith("\n") else reason + "\n")
                sys.stderr.flush()
                return 3
            return 0
        if event == "post_bash":
            sr.post_bash_note(payload)
    except BaseException:  # noqa: BLE001 - a broken gate must not block every command; a broken note is not an error
        return 0
    return 0


if __name__ == "__main__":
    try:
        _code = main()
    except BaseException:  # noqa: BLE001 - never let the hook itself fail a command
        _code = 0
    # SystemExit must NOT be raised inside the guard above, or a refusal (3) would be swallowed.
    sys.exit(_code if isinstance(_code, int) else 0)
