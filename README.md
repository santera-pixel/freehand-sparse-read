# sparse-read (`sr`)

Address-based sparse reading for FreeHand, at the bash boundary. A big file is never copied or cached: it is read
by address `PATH:START-END`. Windows-first, stdlib only, deterministic output (no timestamps, safe for the prompt
cache), no daemon, no port, no MCP server, no LLM calls.

## Install

Requirements: FreeHand, `git` on PATH, Python 3.11+ (stdlib only, nothing to pip install). Built on Windows;
the portable paths should work on macOS/Linux.

```
freehand addons install https://github.com/santera-pixel/freehand-sparse-read
sr doctor
sr selftest
```

- Update: `freehand addons update sparse-read` (git pull + rewrite shims).
- Remove: `freehand addons remove sparse-read` (state in `~/.sparseread` is left alone; delete it to reset).
- Disable without removing: `freehand addons disable sparse-read`.
- The add-on is live the moment it is installed: its `pre_bash`/`post_bash` hooks join the harness right away.
  Both fail open, and the gate can be turned off independently: `sr mode advisory` (no gate), `sr mode native`
  (no hooks at all) or `SR_NATIVE=1 <command>` for one command.

## What it does

- `sr look PATH` - card: lines, bytes, approx tokens, language, shape (incl. csv cols/rows, jsonl field
  histogram, json keys), outline (md headings, code definitions, json keys, csv header), suggested reads.
  `sr look DIR` lists the directory's biggest files. `--json` for machines.
- `sr find PATH PATTERN [-i] [--regex] [--context N] [--from LINE] [--max K]` - numbered matching lines, gaps
  between hunks, `--from` paging in the footer. `sr find DIR PATTERN` searches all text files under a directory.
- `sr slice PATH A B` or `sr slice PATH:A-B` (`-40` = tail) - line-numbered range, default 80 lines, capped at 200,
  `# next:` footer.
- `sr near PATH LINE [--radius N]` - lines around one line, target marked with `>` (default radius 6).
- `sr tail PATH [N]` - the last N lines (default 30).
- `sr run CMD... [--head N] [--tail N]` - run a command whose output may be huge: full output is saved to
  `~/.sparseread/cache/run-<utc>-<hash>.out`, only head/tail are printed, plus that path and the `sr find/slice/look`
  commands to query the rest. Keeps the command's exit code.
- `sr tune` - thresholds, allow list, redirect outcomes (followed / retried / ignored) and advice.
- `sr allow [PATTERN...] [--remove]` - show or edit the gate's allow list (fnmatch on full path, cwd-relative path
  or basename). A `.sparseread.json` with `{"allow": [...]}` in a project adds its own list.
- `sr mode [auto|advisory|native]`, `sr stats [--json] [--session]`, `sr doctor`, `sr selftest`, `sr --version`.

## Hooks

- `pre_bash` gate: refuses (exit 3 + directive) a single simple whole-file read (`cat`, `type`, `more`, `less`,
  `nl`, `Get-Content`, `gc`, `Import-Csv`, `ipcsv`) of an existing file that is over threshold (bulk formats
  log/jsonl/csv/minified/bundle from 12 KB; anything from 20 KB *and* 300 lines). Files written this session
  (mtime >= session start), pipes, redirects, heredocs, scripts and allowed paths are left alone. One refusal
  per (session, path, size, mtime) - re-running the same command is allowed. `SR_NATIVE=1` bypasses on purpose.
- `post_bash` note: if a command's output exceeds ~8k chars, one transcript note is appended (once per file per
  session) with the size and the sparser commands to use next time. Advisory only. When the harness truncated
  that output (over ~40k chars, full text saved at `<session>/log/outputs/tNNN_cK.txt`), the note says so and
  gives that file's path with the exact `sr find` / `sr slice` / `sr look` commands to reach the cut part.
- Outcomes: when the next non-`sr` command runs, each open redirect is settled as `followed` (an `sr` verb ran
  after the redirect), `retried` (the same file was read whole anyway) or `ignored`, and appended to the ledger.
- `sr mode advisory` disables the gate; `sr mode native` disables both hooks.
- Both hooks fail open: any internal error exits 0 so the add-on can never block a session.

## State

`~/.sparseread/` (override with `SR_HOME`): `config.json`, `ledger.jsonl` (append-only, rotated at 2 MB keeping
5,000 lines: gate redirects with `avoided_tokens`, nudges with `spent_tokens`, `sr` verb calls with served tokens,
outcomes), `sessions/<id>.json` (gated, nudged, pending keys), `cache/` (`sr run` outputs, pruned to 40 files).
Delete the folder to reset. `SR_NATIVE=1` in the environment bypasses the gate for one command.

## Verify / test

- `sr doctor` then `sr selftest` (15 checks: classification, allowlist, look/outline, slice, find, near/tail,
  shapes jsonl/csv, directory look/find, run, gate redirects once, outcomes/tune, bypass + native mode, post_bash
  note, truncated-output rescue, stats; runs against temp `SR_HOME`/`FREEHAND_HOME`).
- `python -m unittest discover -s tests` runs the same suite through unittest (CI runs it on Windows and Linux,
  Python 3.11-3.13).
- Skill: `skills/sparse-read/SKILL.md`.

## Interplay

- `q find`/`q body` = code symbols; `q recall` = memory; `q cond`/`fh-fold` = compression after the fact. `sr` is
  the reading boundary for arbitrary files and line ranges, and `sr look` suggests `q find <symbol>` on code files
  when `q` is on PATH.
- Use `sr run` for commands whose output `sr` could not predict; `q cond -- <cmd>` for whatever still gets through.
- Not built: pdf / xlsx extraction, gz hints (would need optional dependencies).

## Inspired by

[SparseReading](https://github.com/Liuzedooong/SparseReading) (MIT) by Liuzedooong: the idea of a training-free
sparse reading layer, a preview/read/raw protocol over addresses, and a benefit gate before spoiling a file.
This add-on is an independent FreeHand-native implementation with a different design - no artifacts, no daemon,
no MCP server: just address-based reads and a gate at the bash boundary. No code is shared with that project.

## License

MIT - see [LICENSE](LICENSE).
