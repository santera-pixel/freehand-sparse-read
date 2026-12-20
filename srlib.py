#!/usr/bin/env python3
"""sparse-read: address-based sparse reading for FreeHand.

A file is never copied, indexed or cached: an address (path:line or path:START-END) is all the agent needs to go
back.  `sr look` describes a file, `sr find` locates lines, `sr slice` prints a line-numbered range.  The pre_bash
gate refuses a whole-file `cat` once per (session, file, size, mtime) and hands back the address; post_bash appends
one transcript note when a big output went through anyway.  Everything is stdlib, stateless apart from a ledger.

Deterministic output: no timestamps in what the verbs print, so prompt caches stay warm.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

VERSION = "0.2.0"
CHARS_PER_TOKEN = 4
BULK_EXTS = [".log", ".jsonl", ".ndjson", ".csv", ".tsv", ".json", ".xml", ".svg", ".html", ".htm", ".sql",
             ".lock", ".min.js", ".min.css", ".map"]
DEFAULTS: dict[str, Any] = {
    "mode": "auto",                 # auto | advisory | native
    "gate": True,
    "min_bytes": 20000,             # a plain text file at least this big ...
    "min_lines": 300,               # ... with at least this many lines is a whole-file read
    "bulk_min_bytes": 12000,        # bulk formats (log/jsonl/csv/...) from this size on
    "minified_line_chars": 1500,    # any text file with a line this long and bulk_min_bytes is bulk
    "nudge_chars": 8000,            # post_bash: output over this many chars gets one transcript note
    "bulk_exts": BULK_EXTS,
    "slice_max_lines": 200,
    "find_max_matches": 25,
    "find_max_lines": 160,
    "outline_max": 30,
    "skip_dirs": ["node_modules", ".git", "__pycache__", "site-packages", "dist-packages", ".venv", "venv",
                  ".mypy_cache", ".pytest_cache", ".ruff_cache"],
    "truncate_chars": 40000,        # post_bash: an output file bigger than this was cut by the harness
    "allow": [],                    # glob patterns (full path, relative path or basename) the gate never refuses
    "near_radius": 6,               # sr near: lines shown either side of the target line
    "tail_lines": 30,               # sr tail: default number of trailing lines
    "dir_max_files": 12,            # sr look DIR: largest files listed
    "run_head": 40,                 # sr run: output lines shown before the pointer to the saved file
}
MODES = ("auto", "advisory", "native")
BS = chr(92)
SR_CMD_RE = re.compile(r"(^|[" + BS + r"s/" + BS + BS + r"])sr(" + BS + r".py)?(" + BS + r"s|$)")
NOT_WHOLE_FILE = {"head", "tail", "sed", "awk", "grep", "egrep", "fgrep", "rg", "findstr", "bat", "curl", "wget",
                  "python", "python3", "node", "git", "diff", "wc", "sort", "uniq", "cut", "tr", "jq", "yq",
                  "sqlite3", "tar", "zip", "unzip"}


# ---- paths and config --------------------------------------------------------------------------------------------- #

def freehand_home() -> Path:
    return Path(os.environ.get("FREEHAND_HOME") or (Path.home() / ".freehand"))


def state_home() -> Path:
    return Path(os.environ.get("SR_HOME") or (Path.home() / ".sparseread"))


def config_path() -> Path:
    return state_home() / "config.json"


def ledger_path() -> Path:
    return state_home() / "ledger.jsonl"


def sessions_dir() -> Path:
    return state_home() / "sessions"


def load_config() -> dict[str, Any]:
    cfg = dict(DEFAULTS)
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for k, v in data.items():
                if k in DEFAULTS:
                    cfg[k] = v
    except (OSError, ValueError):
        pass
    if cfg.get("mode") not in MODES:
        cfg["mode"] = "auto"
    return cfg


def save_config(updates: dict[str, Any]) -> Path:
    cfg: dict[str, Any] = {}
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
        if isinstance(data, dict):
            cfg = data
    except (OSError, ValueError):
        pass
    cfg.update(updates)
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def fmt_k(n: float) -> str:
    n = float(n)
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 10_000:
        return f"{n / 1000:.0f}k"
    if n >= 1000:
        return f"{n / 1000:.1f}k"
    return f"{int(n)}"


def fmt_bytes(n: float) -> str:
    n = float(n)
    if n >= 1_048_576:
        return f"{n / 1_048_576:.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{int(n)} B"


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- file reading ------------------------------------------------------------------------------------------------- #

class ReadError(Exception):
    pass


def decode_bytes(raw: bytes) -> str:
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            pass
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    return raw.decode("utf-8", "replace")


def read_text(path: Path) -> str:
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise ReadError(f"cannot read {path}: {exc.strerror or exc}") from None
    return decode_bytes(raw)


def split_lines(text: str) -> list[str]:
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [ln[:-1] if ln.endswith("\r") else ln for ln in lines]


def is_binary(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            head = fh.read(4096)
    except OSError:
        return True
    if head.startswith(b"\xff\xfe") or head.startswith(b"\xfe\xff"):
        return False
    return b"\x00" in head


def ext_of(path: Path) -> str:
    name = path.name.lower()
    for two in (".min.js", ".min.css"):
        if name.endswith(two):
            return two
    return path.suffix.lower()


def count_lines_bytes(path: Path) -> tuple[int, int]:
    """(bytes, lines) without decoding; lines = newlines (+1 when the last one does not end a line)."""
    total = 0
    newlines = 0
    last = b""
    try:
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(1 << 20)
                if not chunk:
                    break
                total += len(chunk)
                newlines += chunk.count(b"\n")
                last = chunk[-1:]
    except OSError:
        return 0, 0
    if total and last != b"\n":
        newlines += 1
    return total, newlines


_LANG = {".py": "python", ".pyw": "python", ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
         ".jsx": "javascript", ".ts": "typescript", ".tsx": "typescript", ".md": "markdown", ".markdown": "markdown",
         ".rst": "rst", ".txt": "text", ".log": "log", ".json": "json", ".jsonl": "jsonl", ".ndjson": "jsonl",
         ".csv": "csv", ".tsv": "tsv", ".html": "html", ".htm": "html", ".css": "css", ".scss": "css",
         ".xml": "xml", ".yaml": "yaml", ".yml": "yaml", ".toml": "toml", ".ini": "ini", ".cfg": "ini",
         ".go": "go", ".rs": "rust", ".java": "java", ".kt": "kotlin", ".cs": "csharp", ".c": "c", ".h": "c",
         ".cpp": "cpp", ".hpp": "cpp", ".rb": "ruby", ".php": "php", ".swift": "swift", ".sh": "shell",
         ".bash": "shell", ".sql": "sql", ".ps1": "powershell", ".bat": "batch", ".cmd": "batch", ".vue": "vue",
         ".svelte": "svelte"}


def lang_of(path: Path) -> str:
    return _LANG.get(ext_of(path), "text")


# ---- classification of a whole-file read -------------------------------------------------------------------------- #

def tokenize(command: str) -> list[str] | None:
    """Split a simple command into tokens; None when it is not one simple command we can reason about."""
    if any(ch in command for ch in "|&;<>`\n\r") or "$(" in command:
        return None
    out: list[str] = []
    cur = ""
    quote = ""
    for ch in command:
        if quote:
            if ch == quote:
                quote = ""
            else:
                cur += ch
        elif ch in ("'", '"'):
            quote = ch
        elif ch.isspace():
            if cur:
                out.append(cur)
                cur = ""
        else:
            cur += ch
    if quote:
        return None
    if cur:
        out.append(cur)
    return out


def read_targets(command: str) -> list[str] | None:
    """Files a simple whole-file print command would load into context, or None for anything else (pipes,
    redirects, scripts, bounded tools, sr itself)."""
    toks = tokenize(command.strip())
    if not toks:
        return None
    i = 0
    while i < len(toks) and (re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[i]) or toks[i] in ("env", "time", "command")):
        i += 1
    if i >= len(toks):
        return None
    cmd = toks[i].replace("\\", "/").rsplit("/", 1)[-1].lower()
    if cmd.endswith(".exe"):
        cmd = cmd[:-4]
    args = toks[i + 1:]
    if cmd in NOT_WHOLE_FILE or cmd == "sr" or cmd.startswith("sr."):
        return None
    if cmd in ("cat", "type", "more", "less", "nl"):
        if cmd == "nl" and any(a.startswith("-") and not a.startswith("-n") for a in args):
            return None
        files = [a for a in args if not a.startswith("-") or a == "-"]
        return files or None
    if cmd in ("import-csv", "ipcsv"):
        files = [a for a in args if not a.startswith("-")]
        return files or None
    if cmd in ("get-content", "gc"):
        low = [a.lower() for a in args]
        if any(f in low for f in ("-totalcount", "-head", "-first", "-tail", "-last", "-readcount")):
            return None          # already bounded
        files = [a for a in args if not a.startswith("-")]
        return files or None
    return None


def candidate_reason(path: Path, cfg: dict[str, Any]) -> str | None:
    """Why reading *path* whole would be wasteful, or None when it is small or out of scope."""
    try:
        st = path.stat()
    except OSError:
        return None
    if not path.is_file() or st.st_size <= 0:
        return None
    parts = {p.lower() for p in path.parts}
    if parts & {str(d).lower() for d in (cfg.get("skip_dirs") or [])}:
        return None
    ext = ext_of(path)
    min_bulk = int(cfg.get("bulk_min_bytes") or 12000)
    if ext in {str(e).lower() for e in (cfg.get("bulk_exts") or BULK_EXTS)} and st.st_size >= min_bulk:
        return f"{ext} bulk format"
    if st.st_size < int(cfg.get("min_bytes") or 20000) or is_binary(path):
        return None
    size, lines = count_lines_bytes(path)
    if lines < int(cfg.get("min_lines") or 300):
        if size >= min_bulk:
            try:
                longest = max((len(x) for x in split_lines(read_text(path)[:2_000_000])), default=0)
            except ReadError:
                longest = 0
            if longest >= int(cfg.get("minified_line_chars") or 1500):
                return "minified (very long lines)"
        return None
    return f"{lines:,} lines"


def session_start_ts(session_dir: Path | None) -> float | None:
    if session_dir is None:
        return None
    try:
        data = json.loads((Path(session_dir) / "session.json").read_text(encoding="utf-8"))
        created = str(data.get("created") or "")
        if created:
            return datetime.fromisoformat(created).timestamp()
    except (OSError, ValueError, TypeError):
        pass
    return None


def find_session_dir(session: str) -> Path | None:
    if not session:
        return None
    p = freehand_home() / "sessions" / session
    return p if p.is_dir() else None


def resolve_target(raw: str, cwd: str | os.PathLike[str] | None) -> Path:
    p = Path(os.path.expanduser(raw))
    if not p.is_absolute() and cwd:
        p = Path(cwd) / p
    return p


def _allow_patterns(cwd: str | os.PathLike[str] | None, cfg: dict[str, Any]) -> list[str]:
    """cfg["allow"] plus the cwd's .sparseread.json {"allow": [...]} (project-level, optional)."""
    pats = [str(x) for x in (cfg.get("allow") or [])]
    if cwd:
        try:
            data = json.loads((Path(cwd) / ".sparseread.json").read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("allow"):
                pats += [str(x) for x in data["allow"]]
        except (OSError, ValueError, TypeError):
            pass
    return pats


def _allowed(path: Path, cwd: str | os.PathLike[str] | None, cfg: dict[str, Any]) -> bool:
    pats = _allow_patterns(cwd, cfg)
    if not pats:
        return False
    sep = chr(92)
    full = os.path.normcase(str(path)).replace(sep, "/")
    rel = os.path.normcase(_rel(path, cwd)).replace(sep, "/")
    base = os.path.normcase(path.name)
    for pat in pats:
        g = os.path.normcase(pat).replace(sep, "/")
        if fnmatch.fnmatch(full, g) or fnmatch.fnmatch(rel, g) or fnmatch.fnmatch(base, g):
            return True
    return False


def gate_candidates(command: str, cwd: str | os.PathLike[str] | None, cfg: dict[str, Any],
                    session_dir: Path | None = None) -> list[tuple[Path, str]]:
    """Qualifying whole-file read targets in *command* as (path, reason)."""
    files = read_targets(command)
    if not files:
        return []
    started = session_start_ts(session_dir) if session_dir else None
    out: list[tuple[Path, str]] = []
    seen: set[str] = set()
    for raw in files:
        if any(ch in raw for ch in "*?[]") or raw == "-":
            continue
        try:
            p = resolve_target(raw, cwd).resolve()
        except OSError:
            continue
        key = os.path.normcase(str(p))
        if key in seen:
            continue
        seen.add(key)
        if _allowed(p, cwd, cfg):
            continue
        try:
            mtime = p.stat().st_mtime
        except OSError:
            continue
        if started is not None and mtime >= started:
            continue                      # written during this session: the agent is looking at its own work
        reason = candidate_reason(p, cfg)
        if reason:
            out.append((p, reason))
    return out


# ---- ledger and per-session state --------------------------------------------------------------------------------- #

LEDGER_ROTATE_BYTES = 2_000_000
LEDGER_KEEP_LINES = 5000
NL = chr(10)


def _rotate_ledger(path: Path) -> None:
    try:
        if path.stat().st_size < LEDGER_ROTATE_BYTES:
            return
        lines = [ln for ln in path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(NL.join(lines[-LEDGER_KEEP_LINES:]) + NL, encoding="utf-8", newline=NL)
        os.replace(tmp, path)
    except OSError:
        pass


def append_ledger(entry: dict[str, Any]) -> None:
    try:
        path = ledger_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        _rotate_ledger(path)
        with open(path, "a", encoding="utf-8", newline=NL) as fh:
            fh.write(json.dumps({"ts": utcnow(), **entry}, ensure_ascii=False) + NL)
    except OSError:
        pass


def read_ledger() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        with open(ledger_path(), "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except ValueError:
                    continue
                if isinstance(data, dict):
                    out.append(data)
    except OSError:
        pass
    return out


def _state_path(session: str) -> Path:
    return sessions_dir() / f"{re.sub(r'[^A-Za-z0-9._-]', '_', session)}.json"


def load_session_state(session: str) -> dict[str, Any]:
    try:
        data = json.loads(_state_path(session).read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("gated", {})
            data.setdefault("nudged", {})
            return data
    except (OSError, ValueError):
        pass
    return {"gated": {}, "nudged": {}}


def save_session_state(session: str, state: dict[str, Any]) -> None:
    try:
        path = _state_path(session)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    _prune_sessions()


def _prune_sessions(max_age_days: float = 7.0) -> None:
    home = state_home()
    stamp = home / "last_prune"
    try:
        if stamp.exists() and time.time() - stamp.stat().st_mtime < 6 * 3600:
            return
        home.mkdir(parents=True, exist_ok=True)
        stamp.write_text(str(int(time.time())), encoding="utf-8")
        cutoff = time.time() - max_age_days * 86400
        for f in sessions_dir().glob("*.json"):
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
            except OSError:
                pass
    except OSError:
        pass


# ---- the gate decision (pre_bash) --------------------------------------------------------------------------------- #

def file_key(path: Path) -> str:
    try:
        st = path.stat()
        return f"{os.path.normcase(str(path))}|{st.st_size}|{st.st_mtime_ns}"
    except OSError:
        return os.path.normcase(str(path))


def _rel(path: Path, cwd: str | os.PathLike[str] | None) -> str:
    try:
        rel = os.path.relpath(str(path), str(cwd)) if cwd else str(path)
    except ValueError:
        rel = str(path)
    if rel.startswith(".."):
        rel = str(path)
    return rel.replace("\\", "/")


def directive_text(path: Path, reason: str, cwd: str | os.PathLike[str] | None) -> str:
    p = _rel(path, cwd)
    size, lines = count_lines_bytes(path)
    first = min(60, max(1, lines))
    return (
        f"sparse-read: reading {p} whole ({reason}, {fmt_bytes(size)} \u2248 {fmt_k(size / CHARS_PER_TOKEN)} "
        f"tokens) would load all of it into context at once. Read it sparsely instead:\n"
        f"  sr look {p}                  card: size, shape, outline, suggested reads\n"
        f"  sr find {p} \"pattern\" -i     matching lines with line numbers\n"
        f"  sr slice {p} 1 {first}         a line-numbered range (address it as {p}:1-{first})\n"
        f"Then re-run the same command to read it whole (allowed once for this file), or prefix SR_NATIVE=1 to bypass "
        f"on purpose."
    )[:980]


def _resolve_pending(state: dict[str, Any], session: str, command: str, cand_keys: set[str]) -> bool:
    """Settle the outcome of the session's open redirect(s) against the command about to run.

    An `sr ...` command marks the redirect as followed; a whole-file read of the redirected file is a retry;
    anything else means the agent moved on.  Each outcome is appended to the ledger once.
    """
    pending = state.get("pending") or {}
    if not pending:
        return False
    if SR_CMD_RE.search(command):
        changed = False
        for rec in pending.values():
            if not rec.get("used_sr"):
                rec["used_sr"] = True
                changed = True
        return changed
    for key in list(pending.keys()):
        rec = pending.pop(key)
        if rec.get("used_sr"):
            outcome = "followed"
        elif key in cand_keys:
            outcome = "retried"
        else:
            outcome = "ignored"
        try:
            after = round(max(0.0, time.time() - float(rec.get("ts") or time.time())), 1)
        except (TypeError, ValueError):
            after = 0.0
        append_ledger({"kind": "outcome", "session": session, "path": str(rec.get("path") or ""),
                       "outcome": outcome, "after_s": after, "cmd": command[:200]})
    return True


def gate_decision(payload: dict[str, Any], cfg: dict[str, Any] | None = None) -> str | None:
    """pre_bash: the refusal text when the command is a wasteful whole-file read, else None."""
    cfg = cfg or load_config()
    if str(cfg.get("mode")) == "native" or not cfg.get("gate", True):
        return None
    command = str(payload.get("command") or "")
    if not command.strip() or os.environ.get("SR_NATIVE") == "1":
        return None
    toks = tokenize(command.strip()) or []
    if any(t.startswith("SR_NATIVE=1") for t in toks[:4]):
        return None
    session = str(payload.get("session") or "")
    cwd = payload.get("cwd") or os.getcwd()
    cands = gate_candidates(command, cwd, cfg, find_session_dir(session))
    state = load_session_state(session) if session else {"gated": {}, "nudged": {}}
    cand_keys = {file_key(p) for p, _ in cands}
    changed = _resolve_pending(state, session, command, cand_keys) if session else False
    if not cands:
        if changed and session:
            save_session_state(session, state)
        return None
    gated = state["gated"]
    for path, reason in cands:
        key = file_key(path)
        if key in gated:
            continue      # the agent chose to read it whole after the redirect: allowed
        gated[key] = time.time()
        state.setdefault("pending", {})[key] = {"path": str(path), "cmd": command[:200],
                                                "ts": time.time(), "used_sr": False}
        if session:
            save_session_state(session, state)
        size, lines = count_lines_bytes(path)
        append_ledger({"kind": "gate", "session": session, "path": str(path), "cmd": command[:300],
                       "bytes": size, "lines": lines, "reason": reason,
                       "avoided_tokens": round(size / CHARS_PER_TOKEN)})
        return directive_text(path, reason, cwd)
    if changed and session:
        save_session_state(session, state)
    return None


# ---- the post_bash note ------------------------------------------------------------------------------------------- #

def newest_output(session_dir: Path, command: str) -> tuple[Path, int] | None:
    """Output file of the bash call that just finished: newest in log/outputs whose first line is this command."""
    out_dir = Path(session_dir) / "log" / "outputs"
    try:
        files = sorted(out_dir.glob("t*_c*.txt"), key=lambda f: f.stat().st_mtime, reverse=True)[:4]
    except OSError:
        return None
    want = "$ " + command.strip()
    for f in files:
        try:
            with open(f, "rb") as fh:
                head = fh.readline(65536)
                size = fh.seek(0, os.SEEK_END)
        except OSError:
            continue
        if decode_bytes(head).rstrip("\r\n").strip() == want:
            return f, int(size)
    return None


def nudge_text(command: str, chars: int, path: Path | None, cwd: str | os.PathLike[str] | None,
               out_path: Path | None = None, truncated: bool = False, trunc_chars: int = 40000) -> str:
    Q = chr(34)
    spent = f" (last command: {' '.join(command.split())[:140]!r})"
    head = (f"[sparse-read] The previous bash output was {chars:,} chars ≈ {fmt_k(chars / CHARS_PER_TOKEN)} "
            f"tokens{spent}.")
    if truncated and out_path is not None:
        p = str(out_path).replace(chr(92), "/")
        return (head + f" The harness cut it around {trunc_chars:,} chars, but the full text is saved at {p} — "
                f"search or slice that file instead of re-running the command: "
                f"sr find {Q}{p}{Q} {Q}error|fail{Q} --regex -i · sr slice {Q}{p}{Q} 1 80 · sr look {Q}{p}{Q}. "
                f"For output you cannot predict, wrap the command: sr run {Q}<cmd>{Q}.")
    if path is not None:
        rel = _rel(path, cwd)
        how = (f"Next time read it sparsely: sr look {rel} → sr find {rel} {Q}pattern{Q} → "
               f"sr slice {rel} 1 60; ranges are addressed as {rel}:120-180.")
    else:
        how = ("Next time bound the output: sr look PATH / sr find PATH PATTERN / sr slice PATH A B, head, grep, "
               f"or sr run {Q}<cmd>{Q}; q cond -- <cmd> also compresses it.")
    return f"{head} {how}"


def append_transcript_note(session_dir: Path, text: str) -> bool:
    path = Path(session_dir) / "transcript.json"
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
        items = data.get("items") if isinstance(data, dict) else data
        if not isinstance(items, list):
            return False
    except (OSError, ValueError):
        return False
    items = list(items) + [{"role": "user", "content": text}]
    try:
        fd, tmp = tempfile.mkstemp(prefix="transcript.", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps({"items": items}, indent=1, ensure_ascii=False) + "\n")
            os.replace(tmp, path)
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    except OSError:
        return False
    return True


def post_bash_note(payload: dict[str, Any], cfg: dict[str, Any] | None = None) -> str | None:
    """post_bash: append one transcript note when this command's output was large. Returns the note or None."""
    cfg = cfg or load_config()
    if str(cfg.get("mode")) == "native":
        return None
    command = str(payload.get("command") or "")
    if not command.strip() or SR_CMD_RE.search(command):
        return None
    session = str(payload.get("session") or "")
    session_dir = find_session_dir(session)
    if session_dir is None:
        return None
    found = newest_output(session_dir, command)
    if found is None:
        return None
    out_path, size = found
    if size < int(cfg.get("nudge_chars") or 8000):
        return None
    trunc_chars = int(cfg.get("truncate_chars") or 40000)
    truncated = size > trunc_chars
    cwd = payload.get("cwd") or os.getcwd()
    cands = gate_candidates(command, cwd, cfg, session_dir)
    path = cands[0][0] if cands else None
    key = file_key(path) if path is not None else "cmd:" + hashlib.sha1(" ".join(command.split()).encode("utf-8", "replace")).hexdigest()[:16]
    if truncated:
        key += "|trunc"           # a cut output earns one note of its own, pointing at the saved file
    state = load_session_state(session)
    if key in state["nudged"]:
        return None
    text = nudge_text(command, size, path, cwd, out_path=out_path, truncated=truncated, trunc_chars=trunc_chars)
    if not append_transcript_note(session_dir, text):
        return None
    state["nudged"][key] = time.time()
    save_session_state(session, state)
    append_ledger({"kind": "nudge", "session": session, "path": str(path) if path else "",
                   "out_path": str(out_path) if truncated else "", "truncated": truncated,
                   "cmd": command[:300], "chars": size, "spent_tokens": round(size / CHARS_PER_TOKEN)})
    return text


# ---- verbs: look / find / slice ----------------------------------------------------------------------------------- #

_OUTLINE_PATTERNS: dict[str, re.Pattern[str]] = {
    "python": re.compile(r"^(\s*)(?:async\s+)?(?:def|class)\s+([A-Za-z_]\w*)"),
    "javascript": re.compile(r"^(\s*)(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function|class|interface|type|enum)\s+([A-Za-z_$][\w$]*)"),
    "typescript": re.compile(r"^(\s*)(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:async\s+)?(?:function|class|interface|type|enum|namespace)\s+([A-Za-z_$][\w$]*)"),
    "go": re.compile(r"^(\s*)(?:func|type)\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)"),
    "rust": re.compile(r"^(\s*)(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:fn|struct|enum|impl|trait|mod)\s+([A-Za-z_]\w*)"),
    "java": re.compile(r"^(\s*)(?:(?:public|private|protected|static|final|abstract)\s+)*(?:class|interface|enum|record)\s+([A-Za-z_]\w*)"),
    "kotlin": re.compile(r"^(\s*)(?:(?:public|private|internal|open|data|sealed|abstract)\s+)*(?:class|interface|object|fun)\s+([A-Za-z_]\w*)"),
    "csharp": re.compile(r"^(\s*)(?:(?:public|private|protected|internal|static|sealed|abstract|partial)\s+)*(?:class|interface|struct|enum|record|namespace)\s+([A-Za-z_]\w*)"),
    "c": re.compile(r"^(\s*)(?:struct|enum|union|class)\s+([A-Za-z_]\w*)"),
    "cpp": re.compile(r"^(\s*)(?:struct|enum|class|namespace)\s+([A-Za-z_]\w*)"),
    "ruby": re.compile(r"^(\s*)(?:def|class|module)\s+([A-Za-z_]\w*)"),
    "php": re.compile(r"^(\s*)(?:(?:public|private|protected|static|abstract|final)\s+)*(?:function|class|interface|trait)\s+([A-Za-z_]\w*)"),
    "swift": re.compile(r"^(\s*)(?:(?:public|private|internal|open|final)\s+)*(?:func|class|struct|enum|protocol|extension)\s+([A-Za-z_]\w*)"),
    "shell": re.compile(r"^(\s*)(?:function\s+)?([A-Za-z_][\w-]*)\s*\(\)\s*\{"),
}
_MD_HEADING = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")


def outline(lines: Sequence[str], lang: str, limit: int) -> list[str]:
    out: list[str] = []
    if lang == "markdown":
        for i, ln in enumerate(lines, 1):
            m = _MD_HEADING.match(ln)
            if m:
                out.append(f"{i}: {'#' * len(m.group(1))} {m.group(2)[:90]}")
            if len(out) >= limit:
                break
        return out
    if lang == "json":
        for i, ln in enumerate(lines, 1):
            m = re.match(r'^(\s{0,4})"([^"]{1,60})"\s*:', ln)
            if m:
                out.append(f"{i}: {m.group(2)}")
            if len(out) >= limit:
                break
        return out
    if lang in ("csv", "tsv"):
        if lines:
            sep = "\t" if lang == "tsv" else ","
            cols = lines[0].split(sep)
            out.append(f"1: header ({len(cols)} cols): " + sep.join(c.strip().strip('"') for c in cols[:14])[:160])
            if len(lines) > 1:
                out.append(f"2: first row: {lines[1][:120]}")
        return out
    pat = _OUTLINE_PATTERNS.get(lang)
    if pat is not None:
        for i, ln in enumerate(lines, 1):
            m = pat.match(ln)
            if m:
                out.append(f"{i}: {'  ' if m.group(1) else ''}{ln.strip()[:90]}")
            if len(out) >= limit:
                break
        return out
    nonempty = [ln for ln in lines if ln.strip()]
    if nonempty:
        out.append(f"first: {nonempty[0][:110]}")
        if len(nonempty) > 1:
            out.append(f"last:  {nonempty[-1][:110]}")
    return out


def parse_address(raw: str) -> tuple[str, tuple[int, int] | None]:
    """'path:120-180' -> (path, (120, 180)); 'path:120' -> (path, (120, 120)); 'path' -> (path, None)."""
    m = re.match(r"^(.*):(\d+)(?:-(\d+))?$", raw)
    if m and m.group(1) and not re.match(r"^[A-Za-z]$", m.group(1)):
        a = int(m.group(2))
        return m.group(1), (a, int(m.group(3) or a))
    return raw, None


def _open_lines(raw: str, cwd: str | os.PathLike[str] | None) -> tuple[Path, str, list[str]]:
    path = resolve_target(raw, cwd)
    if not path.is_file():
        raise ReadError(f"no such file: {raw}")
    if is_binary(path):
        raise ReadError(f"{raw} is a binary file ({fmt_bytes(path.stat().st_size)}); sr reads text only")
    return path, _rel(path, cwd), split_lines(read_text(path))


def _clamp_range(a: int, b: int, n: int) -> tuple[int, int]:
    a = max(1, a)
    b = min(n, max(a, b))
    return a, b


def cmd_look(raw: str, cwd: str | os.PathLike[str] | None, cfg: dict[str, Any] | None = None) -> str:
    cfg = {**DEFAULTS, **(cfg or load_config())}
    raw, _ = parse_address(raw)
    p0 = resolve_target(raw, cwd)
    if p0.is_dir():
        rp = p0.resolve()
        return cmd_look_dir(rp, _rel(rp, cwd), cwd, cfg)
    path, rel, lines = _open_lines(raw, cwd)
    n = len(lines)
    size = path.stat().st_size
    lang = lang_of(path)
    blank = sum(1 for ln in lines if not ln.strip())
    longest = max((len(ln) for ln in lines), default=0)
    avg = (sum(len(ln) for ln in lines) // n) if n else 0
    out = [f"sparse-read \u00b7 {rel}",
           f"{n:,} lines \u00b7 {fmt_bytes(size)} \u2248 {fmt_k(size / CHARS_PER_TOKEN)} tokens \u00b7 {lang}",
           f"shape: {n - blank:,} non-blank \u00b7 {blank:,} blank \u00b7 longest line {longest:,} chars \u00b7 avg {avg} chars"]
    out.extend(shape_lines(lines, lang, n))
    ol = outline(lines, lang, int(cfg.get("outline_max") or 30))
    if ol:
        out.append(f"outline ({len(ol)} shown, line: text):")
        out.extend("  " + x for x in ol)
    first = min(60, max(1, n))
    out.append("suggested:")
    out.append(f"  sr slice {rel} 1 {first}")
    if lang in ("log", "text", "jsonl"):
        out.append(f"  sr find {rel} \"error|exception|fail|timeout\" --regex -i --context 2")
        if n > 30:
            out.append(f"  sr slice {rel} {n - 29} {n}")
    elif lang == "markdown":
        out.append(f"  sr find {rel} \"^#{1,3} \" --regex")
    elif lang == "json":
        out.append(f"  sr find {rel} \"key\" --context 3")
    else:
        Q = chr(34)
        out.append(f"  sr find {rel} {Q}pattern{Q} -i --context 3")
    if lang in _CODE_LANGS and shutil.which("q"):
        out.append("  q find <symbol>   (code graph: definitions and usages; q is installed)")
    return NL.join(out)


def cmd_slice(raw: str, start: int, end: int | None, cwd: str | os.PathLike[str] | None,
              cfg: dict[str, Any] | None = None) -> str:
    cfg = {**DEFAULTS, **(cfg or load_config())}
    raw, rng = parse_address(raw)
    if rng is not None and start == 0:
        start, end = rng
    path, rel, lines = _open_lines(raw, cwd)
    n = len(lines)
    if n == 0:
        return f"{rel} is empty"
    start = start or 1
    if start < 0:
        start = max(1, n + 1 + start)        # -40: the last 40 lines
    end = start + 79 if end is None else end
    if end < 0:
        end = max(1, n + 1 + end)
    start, end = _clamp_range(start, end, n)
    cap = int(cfg.get("slice_max_lines") or 200)
    want_end = end
    if end - start + 1 > cap:
        end = start + cap - 1
    out = [f"# {rel}:{start}-{end} of {n:,} lines"]
    out.extend(f"{i}: {lines[i - 1]}" for i in range(start, end + 1))
    if end < want_end:
        out.append(f"# capped at {cap} lines; next: sr slice {rel} {end + 1} {min(n, end + cap)}")
    elif end < n:
        out.append(f"# next: sr slice {rel} {end + 1} {min(n, end + 80)}")
    append_ledger({"kind": "verb", "verb": "slice", "path": str(path), "lines": end - start + 1,
                   "chars": sum(len(x) + 1 for x in out), "tokens": round(sum(len(x) + 1 for x in out) / CHARS_PER_TOKEN)})
    return "\n".join(out)


def cmd_find(target: str, pattern: str, cwd: str | os.PathLike[str] | None, *, regex: bool = False,
             ignore_case: bool = False, context: int = 0, max_matches: int | None = None, start_from: int = 0,
             cfg: dict[str, Any] | None = None) -> str:
    cfg = {**DEFAULTS, **(cfg or load_config())}
    raw, rng = parse_address(target)
    p0 = resolve_target(raw, cwd)
    if p0.is_dir():
        rp = p0.resolve()
        return cmd_find_dir(rp, _rel(rp, cwd), pattern, cwd, regex=regex, ignore_case=ignore_case,
                            max_matches=max_matches, cfg=cfg)
    path, rel, lines = _open_lines(raw, cwd)
    n = len(lines)
    lo, hi = (rng if rng else (1, n))
    if start_from:
        lo = max(lo, start_from)
    lo, hi = _clamp_range(lo, hi, n)
    flags = re.IGNORECASE if ignore_case else 0
    try:
        rx = re.compile(pattern, flags) if regex else re.compile(re.escape(pattern), flags)
    except re.error as exc:
        raise ReadError(f"bad regex: {exc}") from None
    limit = int(max_matches or cfg.get("find_max_matches") or 25)
    line_cap = int(cfg.get("find_max_lines") or 160)
    hits = [i for i in range(lo, hi + 1) if rx.search(lines[i - 1])]
    total = len(hits)
    out = [f"# {rel}:{lo}-{hi} \u00b7 {total} match{'es' if total != 1 else ''} for "
           f"{'/' + pattern + '/' if regex else repr(pattern)}" + (" (i)" if ignore_case else "")]
    if total == 0:
        return "\n".join(out)
    shown = 0
    last_printed = 0
    for idx in hits[:limit]:
        a = max(lo, idx - context)
        b = min(hi, idx + context)
        if last_printed and a > last_printed + 1:
            out.append("  ...")
        for j in range(max(a, last_printed + 1), b + 1):
            out.append(f"{j}: {lines[j - 1]}")
            shown += 1
            last_printed = j
            if shown >= line_cap:
                break
        if shown >= line_cap:
            break
    if total > limit:
        nxt = hits[limit] if limit < total else None
        out.append(f"# {total - limit} more matches; next: sr find {rel} \"{pattern}\" \u2014 add --from {nxt}")
    elif shown >= line_cap and last_printed < hi:
        out.append(f"# output capped at {line_cap} lines; next: sr find {rel} \"{pattern}\" --from {last_printed + 1}")
    append_ledger({"kind": "verb", "verb": "find", "path": str(path), "matches": total,
                   "chars": sum(len(x) + 1 for x in out), "tokens": round(sum(len(x) + 1 for x in out) / CHARS_PER_TOKEN)})
    return "\n".join(out)


# ---- verbs added in 0.2: shapes, directory cards, near, tail, find-dir, run, tune ------------------------------- #

def _log_verb(verb: str, path: Path | None, out: Sequence[str], **extra: Any) -> None:
    chars = sum(len(x) + 1 for x in out)
    append_ledger({"kind": "verb", "verb": verb, "path": str(path) if path else "", "chars": chars,
                   "tokens": round(chars / CHARS_PER_TOKEN), **extra})


_JSONL_TYPES = ("null", "bool", "number", "string", "list", "object")
_CODE_LANGS = {"python", "javascript", "typescript", "go", "rust", "java", "kotlin", "csharp", "c", "cpp",
               "ruby", "php", "swift", "shell", "vue", "svelte"}


def _tname(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "list"
    return "object"


def shape_lines(lines: Sequence[str], lang: str, n: int) -> list[str]:
    """Extra deterministic shape facts for structured formats, from a bounded prefix."""
    Q = chr(34)
    out: list[str] = []
    if lang in ("csv", "tsv"):
        sep = chr(9) if lang == "tsv" else ","
        cols = [c.strip().strip(Q) for c in lines[0].split(sep)]
        rows = [ln for ln in lines[1:201] if ln.strip()]
        ragged = sum(1 for ln in rows if ln.count(sep) + 1 != len(cols))
        out.append(f"shape: {n - 1:,} data rows · {len(cols)} cols" +
                   (f" · {ragged} ragged rows in first {len(rows)}" if ragged else ""))
        out.append("cols: " + ", ".join(cols[:30])[:200])
    elif lang == "jsonl":
        fields: dict[str, list[int]] = {}
        sample = 0
        for ln in lines[:200]:
            if not ln.strip():
                continue
            try:
                obj = json.loads(ln)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            sample += 1
            for k, v in obj.items():
                arr = fields.setdefault(str(k), [0] * 6)
                arr[_JSONL_TYPES.index(_tname(v))] += 1
        if sample:
            parts = []
            for k, arr in list(fields.items())[:20]:
                main = max(range(6), key=lambda i: arr[i])
                pct = round(100 * arr[main] / sample)
                parts.append(f"{k}:{_JSONL_TYPES[main]}" + (f" {pct}%" if pct < 100 else ""))
            out.append(f"shape: {sample} parsed objects in first {min(200, len(lines))} lines · fields: " +
                       ", ".join(parts)[:260])
        else:
            out.append("shape: jsonl (no parsed objects in first 200 lines)")
    elif lang == "json":
        depth: dict[int, int] = {}
        for ln in lines[:2000]:
            m = re.match(r'^( *)"([^"]{1,60})" *:', ln)
            if m:
                depth[len(m.group(1))] = depth.get(len(m.group(1)), 0) + 1
        if depth:
            out.append("shape: JSON keys by indent: " + ", ".join(f"{d}sp x{c}" for d, c in sorted(depth.items())[:6]))
    return out


def cmd_look_dir(path: Path, rel: str, cwd: str | os.PathLike[str] | None, cfg: dict[str, Any]) -> str:
    Q = chr(34)
    skip = {str(d).lower() for d in (cfg.get("skip_dirs") or [])}
    files: list[tuple[int, Path]] = []
    total_bytes = 0
    for root, dirs, names in os.walk(path):
        dirs[:] = sorted(d for d in dirs if d.lower() not in skip)
        for nm in names:
            fp = Path(root) / nm
            try:
                st = fp.stat()
            except OSError:
                continue
            total_bytes += st.st_size
            files.append((st.st_size, fp))
    files.sort(key=lambda t: (-t[0], str(t[1]).lower()))
    shown = int(cfg.get("dir_max_files") or 12)
    out = [f"sparse-read · {rel}/ (directory)",
           f"{len(files):,} files · {fmt_bytes(total_bytes)} total · largest {min(len(files), shown)} shown:"]
    big: Path | None = None
    for size, fp in files[:shown]:
        r = _rel(fp, cwd)
        reason = candidate_reason(fp, cfg)
        hint = ""
        if reason:
            if big is None:
                big = fp
            if ext_of(fp) in (".log", ".jsonl", ".ndjson", ".csv", ".tsv"):
                hint = f" → sr find {r} {Q}error|fail{Q} --regex -i"
            else:
                hint = f" → sr look {r}"
        out.append(f"  {fmt_bytes(size):>9}  {r}{hint}")
    out.append("suggested:")
    out.append(f"  sr find {rel} {Q}pattern{Q} -i      literal search across the directory (file:line hits)")
    if big is not None:
        out.append(f"  sr look {_rel(big, cwd)}")
    _log_verb("look", path, out)
    return NL.join(out)


def cmd_near(raw: str, line: int, cwd: str | os.PathLike[str] | None, radius: int = 0,
             cfg: dict[str, Any] | None = None) -> str:
    cfg = {**DEFAULTS, **(cfg or load_config())}
    raw2, rng = parse_address(raw)
    if rng is not None and not line:
        line = rng[0]
    path, rel, lines = _open_lines(raw2, cwd)
    n = len(lines)
    if n == 0:
        return f"{rel} is empty"
    r = max(0, min(int(radius or cfg.get("near_radius") or 6), 80))
    line = max(1, min(int(line or 1), n))
    a, b = max(1, line - r), min(n, line + r)
    out = [f"# {rel}:{a}-{b} of {n:,} lines (near {line}; '>' marks it)"]
    for i in range(a, b + 1):
        out.append(f"{'>' if i == line else ' '}{i}: {lines[i - 1]}")
    if b < n:
        out.append(f"# next: sr slice {rel} {b + 1} {min(n, b + 80)}")
    _log_verb("near", path, out, line=line)
    return NL.join(out)


def cmd_tail(raw: str, count: int, cwd: str | os.PathLike[str] | None, cfg: dict[str, Any] | None = None) -> str:
    cfg = {**DEFAULTS, **(cfg or load_config())}
    raw2, _ = parse_address(raw)
    path, rel, lines = _open_lines(raw2, cwd)
    n = len(lines)
    if n == 0:
        return f"{rel} is empty"
    k = max(1, min(int(count or cfg.get("tail_lines") or 30), int(cfg.get("slice_max_lines") or 200)))
    a = max(1, n - k + 1)
    out = [f"# {rel}:{a}-{n} of {n:,} lines (last {n - a + 1})"]
    out.extend(f"{i}: {lines[i - 1]}" for i in range(a, n + 1))
    _log_verb("tail", path, out)
    return NL.join(out)


_SKIP_EXT = {".pyc", ".pyo", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".zip", ".gz", ".exe", ".dll", ".so",
             ".dylib", ".woff", ".woff2", ".ttf", ".mp3", ".mp4", ".class", ".o", ".a", ".bin"}


def cmd_find_dir(directory: Path, rel: str, pattern: str, cwd: str | os.PathLike[str] | None, *,
                 regex: bool = False, ignore_case: bool = False, max_matches: int | None = None,
                 cfg: dict[str, Any] | None = None) -> str:
    """Recursive literal/regex search under a directory: one file:line hit per matching file, capped."""
    cfg = {**DEFAULTS, **(cfg or load_config())}
    flags = re.IGNORECASE if ignore_case else 0
    try:
        rx = re.compile(pattern, flags) if regex else re.compile(re.escape(pattern), flags)
    except re.error as exc:
        raise ReadError(f"bad regex: {exc}") from None
    limit = int(max_matches or 40)
    skip = {str(d).lower() for d in (cfg.get("skip_dirs") or [])}
    scanned = 0
    hits: list[tuple[Path, int, int, str]] = []
    stop = False
    for root, dirs, names in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d.lower() not in skip)
        for nm in sorted(names):
            fp = Path(root) / nm
            if ext_of(fp) in _SKIP_EXT:
                continue
            try:
                st = fp.stat()
            except OSError:
                continue
            if not fp.is_file() or st.st_size == 0 or st.st_size > 20_000_000:
                continue
            if is_binary(fp):
                continue
            scanned += 1
            try:
                ls = split_lines(read_text(fp))
            except ReadError:
                continue
            first_no, first_txt, total = 0, "", 0
            for i, ln in enumerate(ls, 1):
                if rx.search(ln):
                    total += 1
                    if not first_no:
                        first_no, first_txt = i, ln.strip()[:120]
            if total:
                hits.append((fp, total, first_no, first_txt))
                if len(hits) >= 200:
                    stop = True
                    break
            if scanned >= 4000:
                stop = True
                break
        if stop:
            break
    total_hits = sum(h[1] for h in hits)
    Q = chr(34)
    expr = "/" + pattern + "/" if regex else Q + pattern + Q
    out = [f"# {rel}/ · {total_hits:,} matches in {len(hits)} files ({scanned:,} text files scanned"
           + (", cap reached" if stop else "") + f") for {expr}" + (" (i)" if ignore_case else "")]
    for fp, total, first_no, first_txt in hits[:limit]:
        r = _rel(fp, cwd)
        out.append(f"{r}:{first_no}: {first_txt}" + (f"   ({total} matches)" if total > 1 else ""))
    if len(hits) > limit:
        out.append(f"# {len(hits) - limit} more files matched; narrow the pattern or pass --max")
    if hits:
        r0 = _rel(hits[0][0], cwd)
        out.append(f"# next: sr find {r0} {Q}{pattern}{Q} --context 3 · sr slice {r0} {hits[0][2]} {hits[0][2] + 40}")
    _log_verb("find-dir", directory, out, matches=total_hits)
    return NL.join(out)


def cache_dir() -> Path:
    return state_home() / "cache"


def _prune_cache(max_age_days: float = 7.0) -> None:
    try:
        cutoff = time.time() - max_age_days * 86400
        for f in cache_dir().glob("run-*.out"):
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
            except OSError:
                pass
    except OSError:
        pass


def _clip(line: str, width: int = 240) -> str:
    return line if len(line) <= width else line[: width - 3] + "..."


def cmd_run(command: str, cwd: str | os.PathLike[str] | None, head: int = 0, tail: int = 10,
            cfg: dict[str, Any] | None = None) -> tuple[str, int]:
    """Run CMD with the full output saved to a file; print a bounded head/tail and the address of the rest."""
    cfg = {**DEFAULTS, **(cfg or load_config())}
    h = int(head or cfg.get("run_head") or 40)
    t = max(0, int(tail if tail is not None else 10))
    out_dir = cache_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    digest = hashlib.sha1(command.encode("utf-8", "replace")).hexdigest()[:8]
    out_path = out_dir / f"run-{stamp}-{digest}.out"
    bash = shutil.which("bash")
    argv: Any = [bash, "-c", command] if bash else command
    with open(out_path, "wb") as fh:
        proc = subprocess.run(argv, shell=not bash, cwd=str(cwd) if cwd else None, stdout=fh,
                              stderr=subprocess.STDOUT)
    raw = out_path.read_bytes()
    lines = split_lines(decode_bytes(raw))
    total = len(lines)
    head_lines = lines[:h]
    tail_n = t if t > 0 and total > h else 0
    tail_lines = lines[-tail_n:] if tail_n else []
    omitted = total - len(head_lines) - len(tail_lines)
    out = [f"# run: {' '.join(command.split())[:160]}  (exit {proc.returncode}, {total:,} lines, "
           f"{fmt_bytes(len(raw))})"]
    for i, ln in enumerate(head_lines):
        out.append(f"{i + 1}: {_clip(ln)}")
    if omitted > 0:
        out.append(f"# ... {omitted:,} lines omitted ...")
    if tail_lines:
        start_no = total - len(tail_lines) + 1
        for k, ln in enumerate(tail_lines):
            out.append(f"{start_no + k}: {_clip(ln)}")
    p = str(out_path).replace(chr(92), "/")
    Q = chr(34)
    out.append(f"# full output kept out of context: {p} ({total:,} lines)")
    if omitted > 0:
        out.append(f"# next: sr find {Q}{p}{Q} {Q}error|fail{Q} --regex -i · sr slice {Q}{p}{Q} 1 80 · sr look {Q}{p}{Q}")
    shown_chars = sum(len(x) + 1 for x in out)
    _log_verb("run", out_path, out, saved_tokens=round(max(0, len(raw) - shown_chars) / CHARS_PER_TOKEN))
    _prune_cache()
    return NL.join(out), int(proc.returncode)


def tune_text(cfg: dict[str, Any] | None = None) -> str:
    cfg = cfg or load_config()
    st = stats(cfg)
    allow = [str(x) for x in (cfg.get("allow") or [])]
    out = [f"sparse-read tune (mode {cfg.get('mode')}, gate {cfg.get('gate')})",
           f"  thresholds: plain >= {cfg.get('min_bytes')} B and {cfg.get('min_lines')} lines; "
           f"bulk from {cfg.get('bulk_min_bytes')} B; nudge over {cfg.get('nudge_chars')} chars",
           "  allow list: " + (", ".join(allow)[:240] if allow else "(empty; add with `sr allow PATTERN`)")]
    if st["outcomes"] == 0:
        out.append("  outcomes: no redirect has been followed up yet")
    else:
        out.append(f"  outcomes: {st['followed']} followed (an sr read came next), {st['retried']} retried whole, "
                   f"{st['ignored']} moved on · follow rate {st['follow_rate']:.0%}")
    advice: list[str] = []
    if st["retried"] >= 3 and st["follow_rate"] < 0.5:
        advice.append("many redirects are retried whole: raise min_bytes/bulk_min_bytes or add the noisy files "
                      "with `sr allow PATTERN`")
    if st["follow_rate"] >= 0.8 and st["redirects"] >= 10:
        advice.append("redirects are mostly followed: you could lower bulk_min_bytes (e.g. 8000) to catch more")
    if st["nudges"] > st["followed"] and st["nudges"] >= 3:
        advice.append("more nudges than follows: wrap unpredictable commands as `sr run CMD`")
    if advice:
        out.extend("  advice: " + a for a in advice)
    else:
        out.append("  advice: nothing to change")
    if st["retried_paths"]:
        out.append("  retried whole: " + ", ".join(st["retried_paths"][:5]))
    return NL.join(out)


def cmd_allow(patterns: Sequence[str], remove: bool = False) -> str:
    cfg = load_config()
    allow = [str(x) for x in (cfg.get("allow") or [])]
    changed = False
    for pat in patterns:
        if remove:
            if pat in allow:
                allow.remove(pat)
                changed = True
        elif pat not in allow:
            allow.append(pat)
            changed = True
    if changed:
        save_config({"allow": allow})
    head = ("sparse-read allow list:" if allow
            else "sparse-read allow list: (empty; the gate checks every qualifying file)")
    out = [head] + ["  " + p for p in allow]
    if changed:
        out.append("saved. Patterns match a full path, a path relative to the cwd, or a basename (fnmatch globs); "
                   "a .sparseread.json in a project directory can add its own allow list.")
    return NL.join(out)



# ---- stats, doctor, selftest -------------------------------------------------------------------------------------- #

def stats(cfg: dict[str, Any] | None = None, session: str | None = None) -> dict[str, Any]:
    entries = read_ledger()
    if session:
        entries = [e for e in entries if e.get("session") == session]
    gates = [e for e in entries if e.get("kind") == "gate"]
    nudges = [e for e in entries if e.get("kind") == "nudge"]
    verbs = [e for e in entries if e.get("kind") == "verb"]
    outcomes = [e for e in entries if e.get("kind") == "outcome"]
    followed = sum(1 for e in outcomes if e.get("outcome") == "followed")
    retried = [e for e in outcomes if e.get("outcome") == "retried"]
    ignored = sum(1 for e in outcomes if e.get("outcome") == "ignored")
    resolved = followed + len(retried) + ignored
    by_file: dict[str, int] = {}
    for e in gates:
        p = str(e.get("path") or "")
        by_file[p] = by_file.get(p, 0) + int(e.get("avoided_tokens") or 0)
    by_verb: dict[str, int] = {}
    for e in verbs:
        v = str(e.get("verb") or "?")
        by_verb[v] = by_verb.get(v, 0) + 1
    retried_paths: list[str] = []
    for e in retried:
        rp = str(e.get("path") or "")
        if rp and rp not in retried_paths:
            retried_paths.append(rp)
    return {
        "mode": str((cfg or load_config()).get("mode")),
        "redirects": len(gates),
        "avoided_tokens": sum(int(e.get("avoided_tokens") or 0) for e in gates),
        "avoided_bytes": sum(int(e.get("bytes") or 0) for e in gates),
        "nudges": len(nudges),
        "nudged_tokens_spent": sum(int(e.get("spent_tokens") or 0) for e in nudges),
        "truncated_nudges": sum(1 for e in nudges if e.get("truncated")),
        "verb_calls": len(verbs),
        "tokens_served": sum(int(e.get("tokens") or 0) for e in verbs),
        "by_verb": dict(sorted(by_verb.items())),
        "outcomes": resolved,
        "followed": followed,
        "retried": len(retried),
        "ignored": ignored,
        "follow_rate": round(followed / resolved, 3) if resolved else 0.0,
        "retried_paths": retried_paths,
        "top_files": sorted(by_file.items(), key=lambda kv: -kv[1])[:8],
    }


def stats_text(st: dict[str, Any]) -> str:
    out = [f"sparse-read stats (mode: {st['mode']})",
           f"  redirects: {st['redirects']} whole-file reads turned into an address "
           f"(~{fmt_k(st['avoided_tokens'])} tokens kept out of context, {fmt_bytes(st['avoided_bytes'])})",
           f"  nudges:    {st['nudges']} large output(s) flagged after the fact (~{fmt_k(st['nudged_tokens_spent'])} "
           f"tokens already spent" + (f"; {st['truncated_nudges']} pointed at the harness's saved full output"
                                      if st.get("truncated_nudges") else "") + ")",
           f"  sr verbs:  {st['verb_calls']} calls serving ~{fmt_k(st['tokens_served'])} tokens of targeted text"]
    if st.get("by_verb"):
        out.append("             " + ", ".join(f"{k} {v}" for k, v in st["by_verb"].items()))
    if st.get("outcomes"):
        out.append(f"  outcomes:  {st['followed']} redirects followed by an sr read, {st['retried']} retried whole, "
                   f"{st['ignored']} moved on (follow rate {st['follow_rate']:.0%})")
    if st["top_files"]:
        out.append("  top files redirected:")
        for p, tok in st["top_files"]:
            out.append(f"    {p} (~{fmt_k(tok)} tokens)")
    if not st["redirects"] and not st["nudges"] and not st["verb_calls"]:
        out.append("  (no entries yet: the ledger fills as the gate redirects reads or a big output gets flagged)")
    return NL.join(out)


def doctor() -> str:
    cfg = load_config()
    ok = True
    lines = [f"sparse-read {VERSION} doctor"]
    lines.append(f"  python: {sys.version.split()[0]}")
    home = state_home()
    try:
        home.mkdir(parents=True, exist_ok=True)
        probe = home / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        lines.append(f"  state dir: {home} (writable)")
    except OSError as exc:
        ok = False
        lines.append(f"  state dir: {home} NOT writable ({exc})")
    lines.append(f"  mode: {cfg.get('mode')}  gate: {cfg.get('gate')}  threshold: {cfg.get('min_bytes')} B / "
                 f"{cfg.get('min_lines')} lines, bulk from {cfg.get('bulk_min_bytes')} B")
    allow = [str(x) for x in (cfg.get("allow") or [])]
    lines.append(f"  allow: {len(allow)} pattern(s)" + (": " + ", ".join(allow)[:160] if allow else ""))
    addon_root = Path(__file__).resolve().parent
    manifest = addon_root / "addon.json"
    try:
        m = json.loads(manifest.read_text(encoding="utf-8"))
        hooks = m.get("hooks") or {}
        if hooks.get("pre_bash") and hooks.get("post_bash"):
            lines.append(f"  manifest: {manifest} declares pre_bash + post_bash")
        else:
            ok = False
            lines.append(f"  manifest: {manifest} is missing pre_bash/post_bash hooks")
    except (OSError, ValueError) as exc:
        ok = False
        lines.append(f"  manifest: cannot read addon.json ({exc})")
    shim = freehand_home() / "bin" / ("sr.cmd" if os.name == "nt" else "sr")
    if shim.exists():
        lines.append(f"  cli shim: {shim}")
    else:
        ok = False
        lines.append(f"  cli shim: {shim} missing (run `freehand addons enable sparse-read` or `freehand addons shims`)")
    led = ledger_path()
    bad = 0
    if led.exists():
        for line in led.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip():
                try:
                    json.loads(line)
                except ValueError:
                    bad += 1
        lines.append(f"  ledger: {led} ({len(read_ledger())} entries" + (f", {bad} unreadable lines" if bad else "") + ")")
    else:
        lines.append(f"  ledger: {led} (not created yet)")
    lines.append("  status: OK" if ok else "  status: problems found above")
    return "\n".join(lines)


def selftest() -> str:
    """Exercise classification, the gate, outcomes, the verbs and the note in a throwaway state dir."""
    import shutil as _sh
    old_sr, old_fh = os.environ.get("SR_HOME"), os.environ.get("FREEHAND_HOME")
    tmp = Path(tempfile.mkdtemp(prefix="sr-selftest-"))
    checks: list[str] = []
    try:
        os.environ["SR_HOME"] = str(tmp / "state")
        os.environ["FREEHAND_HOME"] = str(tmp / "fh")
        cfg = load_config()
        big = tmp / "big.log"
        big.write_text("".join(f"2026-01-01 INFO line {i} value={i * 7}" + NL for i in range(1, 6001)), encoding="utf-8")
        small = tmp / "small.txt"
        small.write_text("hello" + NL + "world" + NL, encoding="utf-8")
        py = tmp / "mod.py"
        py.write_text("# doc" + NL + "".join(f"def f{i}():" + NL + f"    return {i}" + NL + NL for i in range(1, 4000)), encoding="utf-8")
        cwd = str(tmp)
        assert read_targets(f"cat {big}") == [str(big)]
        assert read_targets("cat big.log | head -20") is None
        assert gate_candidates(f"cat {small}", cwd, cfg) == []
        assert len(gate_candidates(f"cat {big}", cwd, cfg)) == 1
        checks.append("classification")
        (tmp / ".sparseread.json").write_text(json.dumps({"allow": ["big.log"]}), encoding="utf-8")
        assert gate_candidates(f"cat {big}", cwd, cfg) == []
        assert gate_candidates(f"cat {big}", cwd, {**cfg, "allow": ["*.log"]}) == []
        (tmp / ".sparseread.json").unlink()
        checks.append("allowlist")
        card = cmd_look(str(py), cwd, cfg)
        assert "mod.py" in card and "def f1" in card and "sr slice" in card, card
        checks.append("look/outline")
        sl = cmd_slice(str(big), 10, 14, cwd, cfg)
        assert sl.splitlines()[1].startswith("10: ") and "6,000 lines" in sl, sl
        sl2 = cmd_slice("big.log:1-3", 0, None, cwd, cfg)
        assert sl2.splitlines()[1].startswith("1: "), sl2
        checks.append("slice")
        fd = cmd_find(str(big), " line 42 value=", cwd, cfg=cfg)
        assert "42: 2026-01-01 INFO line 42 value=294" in fd and len(fd.splitlines()) == 2, fd
        fd2 = cmd_find(str(big), r"line (10|20) ", cwd, regex=True, cfg=cfg)
        assert "10: " in fd2 and "20: " in fd2, fd2
        checks.append("find")
        nr = cmd_near(str(big), 42, cwd, 2, cfg)
        assert ">42: 2026-01-01 INFO line 42 value=294" in nr, nr
        tl = cmd_tail(str(big), 3, cwd, cfg)
        assert "6000: " in tl and "5998: " in tl, tl
        checks.append("near/tail")
        jl = tmp / "ev.jsonl"
        jl.write_text(NL.join(json.dumps({"ts": i, "level": "INFO" if i % 5 else "WARN", "msg": f"m{i}"}) for i in range(1, 2001)) + NL, encoding="utf-8")
        card2 = cmd_look(str(jl), cwd, cfg)
        assert "level:string" in card2 and "jsonl" in card2, card2
        cs = tmp / "t.csv"
        cs.write_text("id,name,value" + NL + "".join(f"{i},n{i},{i * 3}" + NL for i in range(1, 2001)), encoding="utf-8")
        card3 = cmd_look(str(cs), cwd, cfg)
        assert "cols: id, name, value" in card3 and "2,000 data rows" in card3, card3
        checks.append("shapes jsonl/csv")
        dcard = cmd_look(str(tmp), cwd, cfg)
        assert "directory" in dcard and "big.log" in dcard, dcard
        fdir = cmd_find(str(tmp), " line 42 value=", cwd, cfg=cfg)
        assert "big.log:42:" in fdir, fdir
        checks.append("directory look/find")
        routext, rcode = cmd_run("echo run-ok && echo run-tail", cwd, 1, 1, cfg)
        assert rcode == 0 and "run-ok" in routext and "full output kept out of context" in routext, routext
        checks.append("run")
        payload = {"session": "selftest-session", "cwd": cwd, "command": f"cat {big}"}
        d1 = gate_decision(payload, cfg)
        assert d1 and "sr look" in d1 and len(d1) <= 1000, d1
        assert gate_decision(payload, cfg) is None
        checks.append("gate redirects once")
        assert gate_decision({"session": "s2", "cwd": cwd, "command": f"cat {big}"}, cfg)
        assert gate_decision({"session": "s2", "cwd": cwd, "command": "sr look big.log"}, cfg) is None
        assert gate_decision({"session": "s2", "cwd": cwd, "command": f"cat {big}"}, cfg) is None
        assert gate_decision({"session": "s3", "cwd": cwd, "command": f"cat {big}"}, cfg)
        assert gate_decision({"session": "s3", "cwd": cwd, "command": "echo hi"}, cfg) is None
        assert gate_decision({"session": "s4", "cwd": cwd, "command": f"cat {big}"}, cfg)
        assert gate_decision({"session": "s4", "cwd": cwd, "command": f"cat {big}"}, cfg) is None
        st_o = stats(cfg)
        assert st_o["followed"] == 1 and st_o["ignored"] == 1 and st_o["retried"] == 2, st_o
        assert "follow rate" in tune_text(cfg)
        checks.append("outcomes/tune")
        assert gate_decision({**payload, "command": f"SR_NATIVE=1 cat {big}"}, cfg) is None
        assert gate_decision(payload, {**cfg, "mode": "native"}) is None
        checks.append("bypass + native mode")
        sdir = tmp / "fh" / "sessions" / "selftest-session"
        (sdir / "log" / "outputs").mkdir(parents=True)
        (sdir / "session.json").write_text(json.dumps({"id": "selftest-session", "created": "2026-01-01T00:00:00+0000"}))
        (sdir / "transcript.json").write_text(json.dumps({"items": [{"role": "user", "content": "hi"}]}))
        (sdir / "log" / "outputs" / "t001_c1.txt").write_text(f"$ cat {big}" + NL + "x" * 20000, encoding="utf-8")
        note = post_bash_note({"session": "selftest-session", "cwd": cwd, "command": f"cat {big}"}, cfg)
        assert note and note.startswith("[sparse-read]"), note
        items = json.loads((sdir / "transcript.json").read_text(encoding="utf-8"))["items"]
        assert len(items) == 2 and items[-1]["content"] == note
        assert post_bash_note({"session": "selftest-session", "cwd": cwd, "command": f"cat {big}"}, cfg) is None
        checks.append("post_bash note")
        (sdir / "log" / "outputs" / "t002_c1.txt").write_text(f"$ cat {tmp}/small.txt" + NL + "y" * 60000, encoding="utf-8")
        note2 = post_bash_note({"session": "selftest-session", "cwd": cwd, "command": f"cat {tmp}/small.txt"}, cfg)
        assert note2 and "The harness cut it" in note2 and "t002_c1.txt" in note2, note2
        checks.append("truncated-output rescue")
        st = stats(cfg)
        assert st["redirects"] >= 1 and st["nudges"] == 2 and st["verb_calls"] >= 3 and st["by_verb"], st
        checks.append("stats")
    except AssertionError as exc:
        return f"selftest FAILED: {exc!r} (passed: {', '.join(checks) or 'none'})"
    finally:
        for key, val in (("SR_HOME", old_sr), ("FREEHAND_HOME", old_fh)):
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        _sh.rmtree(tmp, ignore_errors=True)
    return f"selftest OK ({len(checks)} checks: {', '.join(checks)})"
