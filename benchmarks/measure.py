"""Measure naive whole-file reads vs sr verbs on the deterministic fixture.

Run:  python generate_fixture.py && python measure.py
Writes results.json next to this file. Tokens are estimated as chars / 4,
the same estimator sr stats uses (a real tokenizer differs by ~10-20%).
"""
import json, os, pathlib, shlex, subprocess, sys

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
DEMO = HERE / "demo"
SR_PY = REPO / "sr.py"
ENV = dict(os.environ, SR_HOME=str(HERE / "_state"), SR_SESSION="benchmark", PYTHONIOENCODING="utf-8")

def run(args):
    p = subprocess.run([sys.executable, str(SR_PY), *args], cwd=DEMO, env=ENV,
                       capture_output=True, text=True, encoding="utf-8")
    assert p.returncode == 0, (args, p.returncode, p.stderr)
    return p.stdout

def tok(chars):
    return round(chars / 4)

TASKS = [
    ("orient", "Orient in a 5,000-line log", "logs/orders.log", ["look", "logs/orders.log"]),
    ("find", "Find the one ERROR line", "logs/orders.log", ["find", "logs/orders.log", "ERROR", "--context", "2"]),
    ("slice", "Read lines 2700-2740 around a hit", "logs/orders.log", ["slice", "logs/orders.log", "2700", "2740"]),
    ("map", "Understand the JSONL event schema", "data/events.jsonl", ["map", "data/events.jsonl"]),
    ("symbol", "Locate refund_order in a 700-line module", "src/orders.py", ["find", "src/orders.py", "def refund_order", "--context", "14"]),
    ("tail", "See the latest 30 lines", "logs/orders.log", ["tail", "logs/orders.log", "30"]),
]

def main():
    out = {"method": "tokens estimated as chars/4 (same estimator as sr stats); "
                      "naive = full file read (cat), sparse = real sr output",
           "tasks": []}
    for tid, title, rel, args in TASKS:
        whole = (DEMO / rel).read_text(encoding="utf-8")
        sparse = run(args)
        out["tasks"].append({
            "id": tid, "title": title, "file": rel,
            "naive_cmd": "cat " + rel, "naive_chars": len(whole), "naive_tokens": tok(len(whole)),
            "sparse_cmd": "sr " + " ".join(shlex.quote(a) for a in args),
            "sparse_chars": len(sparse), "sparse_tokens": tok(len(sparse)),
        })
    nt = sum(t["naive_tokens"] for t in out["tasks"])
    st = sum(t["sparse_tokens"] for t in out["tasks"])
    out["totals"] = {"naive_tokens": nt, "sparse_tokens": st, "saved_tokens": nt - st,
                     "saved_pct": round(100 * (nt - st) / nt, 1),
                     "naive_chars": sum(t["naive_chars"] for t in out["tasks"]),
                     "sparse_chars": sum(t["sparse_chars"] for t in out["tasks"])}
    (HERE / "results.json").write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    for t in out["tasks"]:
        print(f"{t['id']:7s} naive {t['naive_tokens']:7,d} tok   sparse {t['sparse_tokens']:6,d} tok   "
              f"x{t['naive_tokens'] / max(t['sparse_tokens'], 1):5.0f}   | {t['sparse_cmd']}")
    print("TOTAL", out["totals"])

if __name__ == "__main__":
    main()
