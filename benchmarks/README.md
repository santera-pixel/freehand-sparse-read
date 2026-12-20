# Benchmarks

Reproducible measurement behind the charts in [`../assets`](../assets).

## Fixture

`generate_fixture.py` creates a deterministic (seeded) 3-file workspace in `demo/`:

| file | size | lines |
| --- | --- | --- |
| `logs/orders.log` | 474 KB | 5,000 |
| `data/events.jsonl` | 481 KB | 3,000 |
| `src/orders.py` | 23 KB | 700 |

## Method

`measure.py` runs six tasks an agent would actually do on that workspace. For each task:

- **naive** = reading the whole file (`cat file`), the thing the gate intercepts;
- **sparse** = the real output of the `sr` verb (`look`, `find`, `slice`, `map`, `tail`).

Tokens are estimated as `chars / 4` — the same estimator `sr stats` uses. A real tokenizer differs by roughly
10–20%, which does not change any conclusion. Nothing is simulated: the sparse numbers are the bytes the CLI
actually printed.

## Results (`results.json`)

| task | naive | sparse | ratio |
| --- | ---: | ---: | ---: |
| orient in a 5,000-line log (`sr look`) | 120,036 | 154 | ×779 |
| find the one ERROR line (`sr find`) | 120,036 | 2,932 | ×41 |
| read lines 2700–2740 (`sr slice`) | 120,036 | 1,050 | ×114 |
| understand the JSONL schema (`sr map`) | 122,357 | 214 | ×572 |
| locate `refund_order` (`sr find`) | 5,794 | 301 | ×19 |
| see the latest 30 lines (`sr tail`) | 120,036 | 786 | ×153 |
| **total** | **608,295** | **5,437** | **×112 (99.1% less)** |

Caveat, stated plainly: naive here means a whole-file read. A harness that truncates tool output (FreeHand cuts
one bash output at 40,000 chars ≈ 10k tokens) reduces the naive column to ~60,000 tokens for these six tasks —
still about 11× more than the sparse column, and it truncates *where* the answer is.

## Reproduce

```
cd benchmarks
python generate_fixture.py
python measure.py
```

The generated `demo/` and `_state/` folders are gitignored.

## Visuals

The PNGs, the animated GIF and the MP4 in `assets/` were rendered from these real captured outputs (Pillow +
matplotlib for the static images, Pillow + ffmpeg for the animation). The gate text in the terminal images is the
verbatim `pre_bash` hook output, not a mock-up.
