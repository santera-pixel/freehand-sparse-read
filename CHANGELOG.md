# Changelog

## 1.0.1 — 2026-12-20

- **Fix:** the CLI resolved its working directory from the `PWD` environment variable before `getcwd()`, so a caller that changed directory programmatically (subprocess, IDE runner, scheduled task) could read the wrong folder. It now uses the real process working directory; regression test added.
- **Fix:** the CLI and the hook now force UTF-8 on stdout/stderr (`errors="replace"`), so `sr look` no longer crashes on a cp1252 Windows console (found by CI on the new test; regression test added).
- **Visuals:** before/after terminal comparison, animated demo (`assets/demo.gif`, `assets/demo.mp4`), token-per-task and context-growth charts, and a how-it-works diagram, all rendered from real command output.
- **Docs:** README rewritten to be short and visual-first (plain-language overview, feature list, install), with the full technical reference moved to `TECHNICAL.md`.
- **Benchmarks:** reproducible six-task benchmark (`benchmarks/`: fixture generator, measurement script, `results.json`): 608,295 → 5,437 tokens, 99.1% less context.

## 1.0.0 - 2026-12-20

### Added
- `sr map PATH` - one-screen profile of jsonl / csv / tsv / json / log files (field types, presence, distinct values,
  numeric and time ranges, fill %, log levels and message templates).
- `sr why` - explains what the add-on did in the current session: mode, thresholds, last redirect and its outcome,
  last note, open redirects, per-file coverage.
- Coverage tracking: `sr slice` / `find` / `near` / `tail` record the lines shown this session; `sr look` prints
  `coverage this session: seen ... · unseen ...` and the gate directive names the next unread line.
- `--json` on every read verb plus `stats`, `mode`, `why`, `tune`, `run`; documented exit-code contract
  (0 ok, 1 internal, 2 bad input, 124 `sr run` timeout, 130 interrupted).
- `sr run --timeout S` (default 300, exit 124, kills the process tree), `--head`, `--tail`.
- `ignore` globs (config `ignore` or `.sparseread.json`) honoured by `sr look DIR` and `sr find DIR`.
- Glob-aware gate: `cat *.log` is checked file by file.
- Non-UTF-8 support: UTF-16 BOM, UTF-8, cp1252, latin-1 fallback; `sr look` shows the encoding when not UTF-8.
- Streaming line reader (1 MB chunks, incremental decoding) and sampling for files over 32 MB.
- `sr doctor --bench`: in-process gate timing and end-to-end hook timing against budgets.
- State files carry `schema` and are migrated on load.
- Single version source: `addon.json`.
- Test suite (`tests/test_v1.py`, 25 tests) and 23 selftest checks; GitHub Actions CI for Windows and Linux,
  Python 3.11-3.13.
- README, SKILL.md and this changelog.

### Fixed
- `sr find` no longer prints matches hidden inside the previous hit's `--context` window as context lines.
- Large-file `sr look` no longer reads the whole file to count lines or bytes.
- README wording for cache pruning (pruned after 7 days, not by count).

## 0.2.0 - 2026-12-20

### Added
- Truncated-output rescue: when the harness cuts a bash output, the `post_bash` note names the saved output file and
  the `sr find` / `sr slice` / `sr look` commands to reach the cut part.
- `sr run CMD` - run a command, keep its full output in a cache file, print head/tail and a pointer; keeps exit code.
- Redirect outcomes (`followed` / `retried` / `ignored`) on the ledger; `sr tune` shows the follow rate and advice.
- `sr look DIR` (biggest files) and `sr find DIR PATTERN` (recursive, bounded).
- `sr near PATH LINE [--radius N]` and `sr tail PATH [N]`.
- Structured shapes in `sr look`: csv cols/rows, jsonl field type histogram, json keys.
- `sr allow` and `.sparseread.json` allow list; `Import-Csv`/`ipcsv` classified as whole-file reads.
- Ledger rotation at 2 MB (keeps the last 5,000 lines); cache pruning.
- `q`-aware suggestions in `sr look` for code files.
- Selftest grown to 15 checks.

### Fixed
- `post_bash` note deduplication no longer uses Python's randomized `hash()`.

## 0.1.0 - 2026-12-20

### Added
- First release: `pre_bash` gate for single simple whole-file reads over threshold (bulk formats from 12 KB;
  anything from 20 KB and 300 lines), refusing once per session with a `sr look` / `sr find` / `sr slice` directive;
  `SR_NATIVE=1` bypass; files written this session exempt.
- `post_bash` advisory note when a command's output exceeds ~8k chars.
- `sr look`, `sr find`, `sr slice`, `sr mode` (auto / advisory / native), `sr stats`, `sr doctor`, `sr selftest`.
- Ledger and per-session state in `~/.sparseread`; stdlib only; fail-open hooks.
