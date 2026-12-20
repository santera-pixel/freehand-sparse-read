---
name: sparse-read
description: Read big files sparsely by address instead of whole. Use before cat/Get-Content on a long file (log, jsonl, csv, bundle, big source) or before a huge-output command: sr look, sr find, sr slice, sr near, sr tail, sr run.
---
# Sparse read

A file is read by address, never copied. The address is `PATH:START-END`; the tools print it for you, and any
later tool call, message or note can refer back to it. There is no artifact to keep in sync, no daemon, no cache
(only `sr run` keeps the full output it wrapped, and tells you its path).

## The verbs

- `sr look PATH` - the card: lines, bytes, approx tokens, language, shape (incl. csv cols/rows, jsonl field
  histogram, json keys), an outline (markdown headings, code definitions, json keys, csv header) and suggested
  reads. `sr look DIR` lists the directory's biggest files. Cheap; run it first on a file you do not know.
- `sr find PATH PATTERN [-i] [--regex] [--context N] [--from LINE] [--max K]` - matching lines with line numbers
  and gaps (`...`) between hunks; a `--from` value in the footer pages forward. `sr find DIR PATTERN` searches
  every text file under a directory and prints `file:line:` hits.
- `sr slice PATH A B` (or `PATH:A-B`, `-40` for the last 40 lines) - a line-numbered range, capped at 200 lines,
  with a `# next:` footer naming the follow-on address.
- `sr near PATH LINE [--radius N]` - lines around one line, the target marked with `>`.
- `sr tail PATH [N]` - the last N lines (default 30).
- `sr run CMD... [--head N] [--tail N]` - run a command whose output may be huge: the full output is saved to
  `~/.sparseread/cache/run-*.out`, only head/tail lines are printed, plus the path and the `sr find/slice/look`
  commands to query the rest.

Typical loop: `sr look f` -> `sr find f "needle"` -> `sr near f 120` or `sr slice f 120 180` -> widen only if
the lines say so.

## When it is worth it

- Whole-file reads over ~300 lines or ~20 KB, and any `log`/`jsonl`/`csv`/minified/bundle file over ~12 KB.
- A file you are about to `cat`, `Get-Content`, or open in an editor-like command. Pipes and `grep`/`head`/`tail`
  are already bounded and are left alone.
- A command whose output you cannot bound (test runs, builds, API dumps, `ls -R`): wrap it in `sr run`.
- Skip it for files written in this session (the gate already allows them) and for small files.

## The gate

A `pre_bash` hook refuses a single simple whole-file read of a big existing file once per session, with a message
naming the file and the `sr look` / `sr find` / `sr slice` commands. Re-running the same command then reads it
whole; that is deliberate, so you are never locked out. `SR_NATIVE=1` in front of a command bypasses on purpose.

`post_bash` adds one note to the transcript if a command's output still exceeds ~8k chars (once per file per
session). When the harness truncated that output (over ~40k chars), the note says so and gives the saved output
file path with the exact `sr find` / `sr slice` / `sr look` commands to reach the part that was cut - use them
instead of re-running the command.

Each redirect's fate is recorded in the ledger: `followed` (an `sr` command ran next), `retried` (the file was
read whole anyway) or `ignored` (moved on). `sr tune` shows the follow rate, the thresholds and the allow list.

- `sr allow PATTERN...` (or a `.sparseread.json` with `{"allow": ["*.log"]}` in a project) exempts files from the
  gate; `sr allow --remove PATTERN` takes one back.
- `sr mode advisory` keeps only the post_bash note (no refusal). `sr mode native` turns the hooks off entirely;
  `sr mode auto` (default) turns both on.
- `sr stats` shows what was redirected and how many tokens stayed out of context; `sr stats --json` for machines.
- `sr doctor` checks python, state dir, manifest hooks and the `sr` shim; `sr selftest` runs the full suite.

## State and interplay

Config `~/.sparseread/config.json` (thresholds, allow list, bulk extensions, slice/find caps), session state
`~/.sparseread/sessions/<id>.json`, append-only ledger `~/.sparseread/ledger.jsonl` (rotated at 2 MB), `sr run`
outputs in `~/.sparseread/cache/`. Delete the folder to reset. Output is deterministic (no timestamps) except
`sr run` cache paths, so repeated reads stay prompt-cache friendly.

- Use `q find` / `q body` for code *symbols* and `q recall` for session memory; `sr` is for arbitrary files and
  line ranges. `sr look` suggests `q find <symbol>` on code files when `q` is installed.
- `q cond -- <cmd>` and the context-fold add-on compress a command's output *after* it was produced; `sr` avoids
  producing it at all. They compose: `sr` first, `q cond` for whatever still gets through.
- For a line range you found once, keep the address `PATH:A-B` in your notes rather than re-running `sr look`.
