# sparse-read (`sr`) — v1.0

Address-based sparse reading for FreeHand, at the bash boundary. A big file is never copied or cached: it is read
by address `PATH:START-END`. Windows-first, stdlib only, deterministic output (no timestamps, safe for the prompt
cache), no daemon, no port, no MCP server, no LLM calls.

## See it

**Without sparse-read, the agent reads the whole file. With it, the gate stops the dump once and points at `sr`.**

![Before/after comparison: cat logs/orders.log vs the blocked gate and sr look, sr find, sr map](assets/before-after.png)

![Animated demo: cat is blocked, then sr look, sr find and sr map answer from the same file](assets/demo.gif)

*Animated demo (~15 s, real command output; [MP4 version](assets/demo.mp4)).*

### What the numbers look like

Six real tasks on a 474 KB log, a 481 KB JSONL stream and a 700-line module — the fixture and method are in
[`benchmarks/`](benchmarks/README.md), and the measurement script is reproducible: **608,295 → 5,437 tokens
(99.1% less context)**.

![Tokens per task: naive whole-file reads vs sr verbs](assets/tokens-per-task.png)

![Cumulative context growth over the same six tasks](assets/context-growth.png)

![How sparse-read works: one gate at the bash boundary](assets/how-it-works.png)

The technical sections start here.

## Install

Requirements: FreeHand, `git` on PATH, Python 3.11+ (stdlib only, nothing to pip install). Built and tested on
Windows; the same code paths run on macOS/Linux (CI runs the suite on both).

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

## 60-second tour

```
sr look   logs/app.log                 # card: size, shape, outline, coverage, suggested reads
sr map    data/events.jsonl            # field histogram, types, time span, sample values
sr find   logs/app.log "error|timeout" --regex -i --context 2
sr slice  logs/app.log 120 180         # or: sr slice logs/app.log:120-180
sr near   logs/app.log 142 --radius 8
sr tail   logs/app.log 40
sr run    "npm test" --tail 30         # full output saved to a file, head/tail printed, 300 s timeout
```

Typical loop: `sr look f` -> `sr map f` (data files) or `sr find f "needle"` -> `sr near f 120` or
`sr slice f 120 180` -> widen only if the lines say so. After you have read some of a file, `sr look f` also
prints `coverage this session: seen 1-60, 200-230 · unseen 61-199, ...` so you can skip what is already in context.

## The verbs

- `sr look PATH|DIR` — card: lines, bytes, approx tokens, language, encoding (shown when not UTF-8), shape (incl.
  csv cols/rows, jsonl field histogram, json keys), outline (md headings, code definitions, json keys, csv header),
  coverage for this session, suggested reads. `sr look DIR` lists the directory's biggest files with hints.
- `sr map PATH` — one-screen profile of a data file: jsonl field types, presence, distinct values or numeric/time
  ranges and examples; csv/tsv columns with inferred type, fill %, distinct count; json keys/array shape; log level
  counts, time span and top message templates (digits normalised). Samples the first 5,000 lines and says so.
- `sr find PATH|DIR PATTERN [-i] [--regex] [--context N] [--from LINE] [--max K]` — numbered matching lines, gaps
  (`...`) between hunks, `--from` paging in the footer. On a directory: one `file:line:` hit per matching file.
- `sr slice PATH A B`, `sr slice PATH:A-B`, `sr slice PATH -40` — line-numbered range, default 80 lines, capped at
  200, `# next:` footer.
- `sr near PATH LINE [--radius N]` — lines around one line, target marked with `>` (default radius 6).
- `sr tail PATH [N]` — the last N lines (default 30).
- `sr run CMD... [--head N] [--tail N] [--timeout S]` — run a command whose output may be huge: full output is
  saved to `~/.sparseread/cache/run-<utc>-<hash>.out`, only head/tail are printed, plus that path and the
  `sr find/slice/look` commands to query the rest. Returns the command's exit code (124 if it timed out; put
  options before CMD).
- `sr tune [--json]` — thresholds, allow list, redirect outcomes (followed / retried / ignored) and advice.
- `sr allow [PATTERN...] [--remove]` — show or edit the gate's allow list (fnmatch on full path, cwd-relative path
  or basename). A `.sparseread.json` in a project can add `{"allow": [...], "ignore": [...]}`.
- `sr mode [auto|advisory|native]`, `sr stats [--json] [--session]`, `sr why [--json]`, `sr doctor [--bench]`,
  `sr selftest`, `sr --version`.

## JSON output and exit codes

Every read verb (`look`, `map`, `find`, `slice`, `near`, `tail`, `run`) and `stats`, `mode`, `why`, `tune` accept
`--json` and print one JSON object on stdout (`{"ok": true, "verb": "...", ...}`; errors are
`{"ok": false, "error": "..."}`). Exit codes: `0` success, `1` internal error, `2` bad input / unreadable file /
usage, `124` from `sr run` when the command timed out, `130` interrupted.

## Hooks

- `pre_bash` gate: refuses (exit 3 + directive) a single simple whole-file read (`cat`, `type`, `more`, `less`,
  `nl`, `Get-Content`, `gc`, `Import-Csv`, `ipcsv`) of an existing file that is over threshold (bulk formats
  log/jsonl/csv/minified/bundle from 12 KB; anything from 20 KB *and* 300 lines). Globs are expanded, so
  `cat *.log` is gated per file. Files written this session (mtime >= session start), pipes, redirects, heredocs,
  scripts and allowed paths are left alone. One refusal per (session, path, size, mtime) - re-running the same
  command is allowed. `SR_NATIVE=1` bypasses on purpose. The directive names what you already read this session
  and the line to continue at.
- `post_bash` note: if a command's output exceeds ~8k chars, one transcript note is appended (once per file per
  session) with the size and the sparser commands to use next time. Advisory only. When the harness truncated
  that output (over ~40k chars, full text saved at `<session>/log/outputs/tNNN_cK.txt`), the note says so and
  gives that file's path with the exact `sr find` / `sr slice` / `sr look` commands to reach the cut part.
- Outcomes: when the next non-`sr` command runs, each open redirect is settled as `followed` (an `sr` verb ran
  after the redirect), `retried` (the same file was read whole anyway) or `ignored`, and appended to the ledger.
- `sr why` explains what the add-on did in the current session: mode, thresholds, state file, counts, the last
  redirect and its outcome, the last note, open redirects, and the coverage of each file you touched.
- `sr mode advisory` disables the gate; `sr mode native` disables both hooks.
- Both hooks fail open: any internal error exits 0 so the add-on can never block a session.

## State and configuration

`~/.sparseread/` (override with `SR_HOME`):

- `config.json` — thresholds (`min_bytes`, `min_lines`, `bulk_min_bytes`, `nudge_chars`, `truncate_chars`,
  `slice_max_lines`, `find_max_matches`, `find_max_lines`, `outline_max`, `near_radius`, `tail_lines`,
  `run_timeout`, `map_sample`), `allow`, `ignore`, `bulk_exts`, `skip_dirs`, `mode`. Edit it or use the verbs.
- `sessions/<id>.json` — per-session state (`schema`, `gated`, `nudged`, `pending`, `seen` line ranges). The session
  id comes from `$FREEHAND_SESSION` (set by FreeHand for every bash command); `SR_SESSION` overrides it. Older
  state files are migrated on load.
- `ledger.jsonl` — append-only, rotated at 2 MB keeping 5,000 lines: gate redirects with `avoided_tokens`, notes
  with `spent_tokens`, `sr` verb calls with served tokens, outcomes.
- `cache/` — `sr run` outputs, pruned after 7 days.

Delete the folder to reset. `SR_NATIVE=1` in the environment bypasses the gate for one command. Token figures are
estimates (`chars / 4`); a real tokenizer differs by roughly 10-20%.

## Verify / test

- `sr doctor` (add `--bench`) checks python, state dir, manifest hooks, the `sr` shim and all paths, and with
  `--bench` times the gate in-process and end-to-end against budgets (25 ms in-process, 300 ms per hook).
- `sr selftest` runs 23 checks against temp `SR_HOME`/`FREEHAND_HOME`: classification, glob gate, allow list,
  look/outline, encodings, slice, find, near/tail, shapes, map, directory look/find + ignore globs, run + timeout,
  gate redirects once, coverage + `sr why`, outcomes/tune, state migration, bypass + native mode, post_bash note,
  truncated-output rescue, stats, version single source.
- `python -m unittest discover -s tests` runs the suite through unittest (CI runs it on Windows and Linux,
  Python 3.11-3.13).
- Skill: `skills/sparse-read/SKILL.md`.

## Interplay

- `q find`/`q body` = code symbols; `q recall` = memory; `q cond`/`fh-fold` = compression after the fact. `sr` is
  the reading boundary for arbitrary files and line ranges, and `sr look` suggests `q find <symbol>` on code files
  when `q` is on PATH.
- Use `sr run` for commands whose output `sr` could not predict; `q cond -- <cmd>` for whatever still gets through.
- Not built: pdf / xlsx extraction, gz hints (would need optional dependencies).

## Upgrading from 0.2

Drop-in. `addon.json` is the single source of the version (0.2.0 -> 1.0.0); state files from 0.2 are migrated
automatically on first load; the ledger format gains new `kind` values (`outcome`) that older readers ignore.
New in 1.0: `sr map`, `sr why`, coverage tracking, `--json` on every verb, `sr run --timeout`, ignore globs,
glob-aware gating, non-UTF-8 encodings, streaming reads for very large files, exit-code contract, `sr doctor --bench`,
more selftest checks.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| A command you want gated is not | It was written this session, is allowed, or is not a single simple whole-file read. `sr why` says what was decided. |
| A command was refused and you really want it whole | Re-run it (allowed once) or prefix `SR_NATIVE=1`. |
| Too many refusals in a project | `sr mode advisory`, or `sr allow "*.log"` / `.sparseread.json`. |
| Hooks seem dead | `sr doctor`; then `freehand addons enable sparse-read` and restart FreeHand. |
| `sr` not found | `freehand addons doctor` rewrites shims; or run `python <addon>/sr.py`. |
| Want a clean slate | Delete `~/.sparseread`. |

## Inspired by

[SparseReading](https://github.com/Liuzedooong/SparseReading) (MIT) by Liuzedooong: the idea of a training-free
sparse reading layer, a preview/read/raw protocol over addresses, and a benefit gate before spoiling a file.
This add-on is an independent FreeHand-native implementation with a different design - no artifacts, no daemon,
no MCP server: just address-based reads and a gate at the bash boundary. No code is shared with that project.

## License

MIT - see [LICENSE](LICENSE).
