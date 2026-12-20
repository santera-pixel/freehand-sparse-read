# sparse-read (`sr`)

**Stop your coding agent from dumping whole files into its context.** It reads the file by line numbers instead —
just the part it needs.

![Before/after: without sparse-read the agent reads the whole 474 KB log; with it the read is stopped once and three tiny lookups answer the same question](assets/before-after.png)

![Animated demo: cat is blocked, then sr look, sr find and sr map answer from the same file](assets/demo.gif)

*~15 second demo, real output ([MP4](assets/demo.mp4)). Six real tasks on a 474 KB log + 481 KB data file:
**608,295 → 5,437 tokens, 99.1% less context.** Charts and method below.*

![Tokens per task: naive whole-file reads vs sr verbs](assets/tokens-per-task.png)

![Cumulative context growth: naive grows past the window, sparse stays tiny](assets/context-growth.png)

![How it works: one gate at the bash boundary](assets/how-it-works.png)

## What it is

When an agent wants to read a big file, it usually runs `cat` (or `Get-Content`) and swallows the whole thing —
hundreds of thousands of tokens, most of it irrelevant, and it pushes earlier work out of the context window.

Sparse-read sits at the bash boundary and steps in once. It catches that whole-file read and says: *don't dump it —
ask for the part you need.* The agent then looks at the file's contents page, searches it, and reads only the lines
that matter. The file itself is never copied or cached; every read is addressed by line range (`file.log:120-180`).

It is a FreeHand add-on. No server, no background process, no API calls, nothing to install beyond Python.

## What you get

- **A gentle gate.** The first time an agent tries to read a huge file whole, the command is stopped and replaced
  with a hint on how to read it in pieces. Run it again and it goes through. Allow-list files or turn the gate off
  whenever you like — it can never leave you stuck.
- **A contents card for any file.** `sr look` shows size, format, structure (headings, functions, columns, fields)
  and where to start reading. Works on files and folders.
- **Search, don't read.** `sr find` returns matching lines with a little context; `sr map` profiles a data file
  (field types, ranges, top message patterns); `sr slice`, `sr near`, `sr tail` fetch exactly the lines asked for.
- **Rescue for huge command output.** `sr run "npm test"` saves the full output to a file and shows just the head
  and tail, with the commands to dig into the rest.
- **Remembers what was already read.** It tracks which lines of each file are already in context, so the agent
  doesn't read the same part twice.
- **Receipts.** `sr stats` shows tokens saved; `sr why` explains what it did in this session; `sr tune` shows
  whether agents followed the advice.
- **Boring on purpose.** Standard-library Python only, deterministic output, works on Windows (and Linux/macOS).

## Install

```
freehand addons install https://github.com/santera-pixel/freehand-sparse-read
sr doctor
```

Requires FreeHand and Python 3.11+. Update with `freehand addons update sparse-read`; remove with
`freehand addons remove sparse-read`. The gate is active as soon as it's installed; `sr mode advisory` turns it
off, `sr mode native` disables the hooks entirely.

## Want the details?

| | |
| --- | --- |
| [TECHNICAL.md](TECHNICAL.md) | Every command and flag, hooks, JSON output and exit codes, state and config, testing, troubleshooting, and the design notes |
| [benchmarks/README.md](benchmarks/README.md) | How the token numbers were measured, and how to reproduce them |
| [CHANGELOG.md](CHANGELOG.md) | What changed in each version |
| [skills/sparse-read/SKILL.md](skills/sparse-read/SKILL.md) | The skill that teaches an agent to use `sr` |
| [LICENSE](LICENSE) | MIT |

Inspired by [SparseReading](https://github.com/Liuzedooong/SparseReading); this is an independent FreeHand-native
implementation — details in [TECHNICAL.md](TECHNICAL.md#inspired-by).
