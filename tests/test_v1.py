"""v1.0 behaviour tests: glob gating, encodings, streaming find equivalence, coverage, JSON data, CLI."""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ADDON = HERE.parent
sys.path.insert(0, str(ADDON))
import srlib as sr  # noqa: E402

NL = chr(10)
SR_PY = str(ADDON / "sr.py")


def _naive_find(lines, pattern, lo, hi, context, limit, line_cap, regex=False, ignore_case=False):
    """Reference implementation of _find_file on an in-memory list (the v0.2 algorithm)."""
    flags = re.IGNORECASE if ignore_case else 0
    rx = re.compile(pattern, flags) if regex else re.compile(re.escape(pattern), flags)
    hits = [i for i in range(lo, hi + 1) if rx.search(lines[i - 1])]
    total = len(hits)
    body = []
    shown = 0
    last_printed = 0
    for idx in hits[:limit]:
        a = max(lo, idx - context)
        b = min(hi, idx + context)
        if last_printed and a > last_printed + 1:
            body.append("  ...")
        for j in range(max(a, last_printed + 1), b + 1):
            body.append(f"{j}: {lines[j - 1]}")
            shown += 1
            last_printed = j
            if shown >= line_cap:
                break
        if shown >= line_cap:
            break
    return body, total, hits, shown, last_printed


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sr-test-"))
        self._env = {k: os.environ.get(k) for k in ("SR_HOME", "FREEHAND_HOME", "SR_SESSION", "FREEHAND_SESSION")}
        os.environ["SR_HOME"] = str(self.tmp / "state")
        os.environ["FREEHAND_HOME"] = str(self.tmp / "fh")
        os.environ["FREEHAND_SESSION"] = ""
        os.environ.pop("SR_SESSION", None)
        self.cwd = str(self.tmp)
        self.cfg = sr.load_config()

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cli(self, *args):
        env = dict(os.environ)
        return subprocess.run([sys.executable, SR_PY, "--cwd", self.cwd, *args], capture_output=True,
                              text=True, encoding="utf-8", env=env, timeout=60)

    def write(self, name, text, encoding="utf-8"):
        p = self.tmp / name
        p.write_text(text, encoding=encoding)
        return p

    def biglog(self, name="big.log", n=4000):
        p = self.write(name, "".join(f"2026-01-01 INFO line {i} value={i * 7}{NL}" for i in range(1, n + 1)))
        old = time.time() - 3 * 86400
        os.utime(p, (old, old))
        return p


class ClassificationTests(Base):
    def test_read_targets(self):
        self.assertEqual(sr.read_targets("cat a.log b.log"), ["a.log", "b.log"])
        self.assertEqual(sr.read_targets("cat -n a.log"), ["a.log"])
        self.assertEqual(sr.read_targets('type "my file.log"'), ["my file.log"])
        self.assertEqual(sr.read_targets("Get-Content x.log -TotalCount 5"), None)
        self.assertEqual(sr.read_targets("Get-Content x.log"), ["x.log"])
        self.assertEqual(sr.read_targets("Import-Csv t.csv"), ["t.csv"])
        self.assertEqual(sr.read_targets("cat x.log | head"), None)
        self.assertEqual(sr.read_targets("cat x.log > out.txt"), None)
        self.assertEqual(sr.read_targets("head -50 x.log"), None)
        self.assertEqual(sr.read_targets("sed -n 1,50p x.log"), None)
        self.assertEqual(sr.read_targets("cat <(echo hi)"), None)
        self.assertEqual(sr.read_targets("sr look x.log"), None)
        self.assertEqual(sr.read_targets("LC_ALL=C cat x.log"), ["x.log"])
        self.assertEqual(sr.read_targets("python -c 'print(1)'"), None)


class GateTests(Base):
    def test_glob_expansion_gates(self):
        d = self.tmp / "globs"
        d.mkdir()
        g1 = self.biglog("globs/g1.log")
        self.assertEqual([p for p, _ in sr.gate_candidates("cat *.log", str(d), self.cfg)], [g1.resolve()])
        self.assertEqual([p for p, _ in sr.gate_candidates("cat g?.log", str(d), self.cfg)], [g1.resolve()])
        self.assertEqual(sr.gate_candidates("cat *.txt", str(d), self.cfg), [])
        self.assertEqual(sr.gate_candidates(f"cat {d}/*.log", self.cwd, self.cfg)[0][0], g1.resolve())

    def test_gate_refuses_glob_once(self):
        d = self.tmp / "globs"
        d.mkdir()
        self.biglog("globs/g1.log")
        payload = {"session": "g1", "cwd": str(d), "command": "cat *.log"}
        first = sr.gate_decision(payload, self.cfg)
        self.assertTrue(first and "g1.log" in first and "sr slice" in first)
        self.assertIsNone(sr.gate_decision(payload, self.cfg))

    def test_written_this_session_exempt(self):
        fh = self.tmp / "fh" / "sessions" / "x"
        fh.mkdir(parents=True)
        import datetime
        created = datetime.datetime.now().astimezone().isoformat()
        (fh / "session.json").write_text(json.dumps({"id": "x", "created": created}))
        p = self.write("fresh.log", "".join("2026-01-01 INFO line" + NL for _ in range(4000)))
        self.assertEqual(sr.gate_candidates(f"cat {p}", self.cwd, self.cfg, fh), [])

    def test_allow_and_ignore_globs(self):
        d = self.tmp / "proj"
        d.mkdir()
        f = self.biglog("proj/a.log")
        self.assertEqual(len(sr.gate_candidates(f"cat {f}", str(d), self.cfg)), 1)
        (d / ".sparseread.json").write_text(json.dumps({"allow": ["a.log"], "ignore": ["sub/**"]}))
        self.assertEqual(sr.gate_candidates(f"cat {f}", str(d), self.cfg), [])
        self.assertEqual(sr._ignore_patterns(str(d), self.cfg), ["sub/**"])


class EncodingTests(Base):
    def test_cp1252(self):
        p = self.tmp / "cp.csv"
        p.write_bytes(("name,note" + NL + "a,caf" + chr(233) + NL + "b," + chr(8364) + "5" + NL).encode("cp1252"))
        self.assertEqual(sr.file_encoding(p), "cp1252")
        self.assertIn("caf" + chr(233), sr.read_text(p))
        t, d = sr.find_data(str(p), "caf" + chr(233), self.cwd, cfg=self.cfg)
        self.assertEqual(d["total"], 1)
        self.assertIn("cp1252", sr.cmd_look(str(p), self.cwd, self.cfg))

    def test_utf16_and_bom(self):
        p = self.tmp / "u16.txt"
        p.write_bytes(("h" + chr(233) + "llo" + NL + "b" + NL).encode("utf-16"))
        self.assertEqual(sr.file_encoding(p), "utf-16")
        self.assertEqual(list(sr.iter_lines(p)), ["h" + chr(233) + "llo", "b"])
        q = self.tmp / "bom.txt"
        q.write_bytes(bytes([239, 187, 191]) + ("hi" + NL + "there" + NL).encode("utf-8"))
        self.assertEqual(list(sr.iter_lines(q)), ["hi", "there"])
        self.assertEqual(sr.file_encoding(q), "utf-8")

    def test_latin1_fallback(self):
        raw = bytes([0x81]) + b"abc" + bytes([10])  # 0x81 is invalid in cp1252
        p = self.tmp / "l1.txt"
        p.write_bytes(raw)
        self.assertEqual(sr.file_encoding(p), "latin-1")
        self.assertEqual(list(sr.iter_lines(p)), [chr(0x81) + "abc"])


class StreamingFindTests(Base):
    def test_find_matches_reference(self):
        rows = []
        for i in range(1, 401):
            if i % 7 == 0:
                rows.append(f"{i} ERROR boom {i}")
            elif i % 11 == 0:
                rows.append(f"{i} warn {i} ERROR minor")
            else:
                rows.append(f"{i} ok value={i}")
        p = self.write("mix.log", NL.join(rows) + NL)
        lines = rows
        for ctx in (0, 1, 3, 10):
            for limit, cap in ((3, 160), (25, 160), (200, 20), (1, 5)):
                out, data = sr._find_file(p, "mix.log", "ERROR", 1, 400, regex=False, ignore_case=False,
                                          context=ctx, limit=limit, line_cap=cap)
                body, total, hits, shown, last_printed = _naive_find(lines, "ERROR", 1, 400, ctx, limit, cap)
                msg = f"ctx={ctx} limit={limit} cap={cap}"
                self.assertEqual(total, data["total"], msg)
                self.assertEqual(out[1:1 + len(body)], body, msg)

    def test_find_range_and_from(self):
        p = self.biglog()
        t, d = sr.find_data(f"{p}:100-200", " line 1", self.cwd, cfg=self.cfg)
        self.assertEqual(d["lo"], 100)
        self.assertEqual(d["hi"], 200)
        self.assertTrue(all(100 <= x["n"] <= 200 for x in d["lines"]))
        t2, d2 = sr.find_data(str(p), " line 4", self.cwd, start_from=4000, cfg=self.cfg)
        self.assertTrue(all(x["n"] >= 4000 for x in d2["lines"]))
        self.assertEqual(d2["total"], 1)

    def test_slice_streaming_and_json(self):
        p = self.biglog()
        text, d = sr.slice_data(str(p), 10, 12, self.cwd, self.cfg)
        self.assertEqual([x["n"] for x in d["lines"]], [10, 11, 12])
        self.assertEqual(d["total_lines"], 4000)
        self.assertEqual(d["next"], 13)
        text, d = sr.slice_data(str(p), -3, None, self.cwd, self.cfg)
        self.assertEqual([x["n"] for x in d["lines"]], [3998, 3999, 4000])

    def test_tail_and_near(self):
        p = self.biglog()
        t, d = sr.tail_data(str(p), 3, self.cwd, self.cfg)
        self.assertEqual([x["n"] for x in d["lines"]], [3998, 3999, 4000])
        t, d = sr.near_data(str(p), 50, self.cwd, 2, self.cfg)
        self.assertEqual((d["start"], d["end"]), (48, 52))
        self.assertEqual([x["n"] for x in d["lines"] if x["target"]], [50])
        self.assertIn(">50: ", t)


class CoverageTests(Base):
    def test_merge_clip_complement(self):
        self.assertEqual(sr.merge_ranges([[5, 9], [1, 4], [20, 20], [10, 12]]), [[1, 12], [20, 20]])
        self.assertEqual(sr.clip_ranges([[0, 5], [3900, 5000]], 4000), [[1, 5], [3900, 4000]])
        self.assertEqual(sr._complement([[1, 10], [21, 30]], 40), [[11, 20], [31, 40]])
        self.assertEqual(sr._range_str([[1, 3], [5, 5]]), "1-3, 5")

    def test_session_coverage_recorded_by_verbs(self):
        p = self.biglog()
        os.environ["SR_SESSION"] = "cov"
        sr.cmd_slice(str(p), 10, 20, self.cwd, self.cfg)
        sr.cmd_near(str(p), 100, self.cwd, 2, self.cfg)
        sr.cmd_find(str(p), " line 200 ", self.cwd, cfg=self.cfg)
        sr.cmd_tail(str(p), 5, self.cwd, self.cfg)
        self.assertEqual(sr.seen_ranges(p), [[10, 20], [98, 102], [200, 200], [3996, 4000]])
        card = sr.cmd_look(str(p), self.cwd, self.cfg)
        self.assertIn("coverage this session: seen 10-20, 98-102, 200, 3996-4000", card)
        self.assertIn("unseen 1-9, 21-97", card)
        os.environ["SR_SESSION"] = "cov2"
        sr.cmd_slice(str(p), 1, 50, self.cwd, self.cfg)
        card2 = sr.cmd_look(str(p), self.cwd, self.cfg)
        self.assertIn("sr slice big.log 51 110", card2)
        os.environ["SR_SESSION"] = "cov"
        gate = sr.gate_decision({"session": "cov", "cwd": self.cwd, "command": f"cat {p}"}, self.cfg)
        self.assertIn("Already read this session: 10-20", gate)
        self.assertLessEqual(len(gate), 1000)

    def test_no_session_no_coverage(self):
        p = self.biglog()
        sr.cmd_slice(str(p), 1, 5, self.cwd, self.cfg)
        self.assertEqual(sr.seen_ranges(p), [])
        self.assertNotIn("coverage", sr.cmd_look(str(p), self.cwd, self.cfg))


class DataTests(Base):
    def test_look_json_shape(self):
        p = self.write("m.py", "# doc" + NL + "def f1():" + NL + "    return 1" + NL)
        t, d = sr.look_data(str(p), self.cwd, self.cfg)
        self.assertEqual(d["verb"], "look")
        self.assertEqual(d["lang"], "python")
        self.assertTrue(any("def f1" in x for x in d["outline"]))
        self.assertEqual(d["lines"], 3)
        dd = self.tmp / "d"
        dd.mkdir()
        self.write("d/a.txt", "hello" + NL)
        t, d = sr.look_data(str(dd), self.cwd, self.cfg)
        self.assertEqual(d["dir"].split("/")[-1], "d")
        self.assertEqual(d["files"], 1)

    def test_map_profiles(self):
        jl = self.write("e.jsonl", NL.join(json.dumps({"ts": f"2026-01-01T00:00:{i % 60:02d}Z", "level":
                                                       "ERROR" if i % 4 == 0 else "INFO", "n": i})
                                          for i in range(1, 301)) + NL)
        t, d = sr.map_data(str(jl), self.cwd, self.cfg)
        f = d["profile"]["fields"]
        self.assertEqual(d["profile"]["objects"], 300)
        self.assertEqual(f["level"]["distinct"], 2)
        self.assertEqual(f["n"]["min"], 1)
        self.assertEqual(f["ts"]["min"], "2026-01-01T00:00:00Z")
        cs = self.write("t.csv", "id,name,val" + NL + "1,a,2.5" + NL + "2,b,3.5" + NL + "3,c," + NL)
        t, d = sr.map_data(str(cs), self.cwd, self.cfg)
        cols = {c["name"]: c for c in d["profile"]["cols"]}
        self.assertTrue(cols["id"]["type"].startswith("number 1..3"))
        self.assertEqual(cols["val"]["fill"], 67)
        js = self.write("c.json", json.dumps({"name": "x", "items": [1, 2], "cfg": {"a": 1}}))
        t, d = sr.map_data(str(js), self.cwd, self.cfg)
        self.assertEqual(d["profile"]["keys"]["items"], "list[2] of number")
        lg = self.write("s.log", NL.join(f"2026-01-01 00:00:{i % 60:02d} INFO line {i} value={i}" if i % 5 else
                                         f"2026-01-01 00:00:{i % 60:02d} ERROR line {i} value={i}"
                                         for i in range(60)) + NL)
        t, d = sr.map_data(str(lg), self.cwd, self.cfg)
        self.assertEqual(d["profile"]["levels"], {"INFO": 48, "ERROR": 12})
        self.assertEqual(d["profile"]["templates"][0]["template"], "INFO line # value=#")
        self.assertIn("sr map", sr.cmd_look(str(lg), self.cwd, self.cfg))
        t, d = sr.map_data(str(self.write("plain.md", "# hi" + NL + "text" + NL)), self.cwd, self.cfg)
        self.assertEqual(d.get("fallback"), "look")

    def test_ignore_in_dir_verbs(self):
        d = self.tmp / "proj"
        d.mkdir()
        (d / "node").mkdir()
        self.write("proj/keep.txt", "needle one" + NL)
        self.write("proj/skip.txt", "needle two" + NL)
        self.write("proj/node/deep.txt", "needle three" + NL)
        (d / ".sparseread.json").write_text(json.dumps({"ignore": ["skip.txt", "node/*"]}))
        t, data = sr.find_data(str(d), "needle", self.cwd, cfg=self.cfg)
        self.assertEqual([h["path"].split("/")[-1] for h in data["hits"]], ["keep.txt"])
        t, data = sr.look_data(str(d), self.cwd, self.cfg)
        self.assertEqual(data["ignored"], 2)
        self.assertNotIn("skip.txt", t)


class StateTests(Base):
    def test_migration(self):
        p = self.tmp / "state" / "sessions" / "old.json"
        p.parent.mkdir(parents=True)
        p.write_text(json.dumps({"gated": {"a|1|2": 1.0}, "nudged": {"b": 2.0}}))
        st = sr.load_session_state("old")
        self.assertEqual(st["schema"], sr.STATE_SCHEMA)
        self.assertEqual(st["seen"], {})
        self.assertEqual(st["pending"], {})
        self.assertEqual(st["gated"], {"a|1|2": 1.0})
        sr.record_seen(self.tmp / "x.txt", [[1, 5]], "old")
        st2 = sr.load_session_state("old")
        self.assertEqual(list(st2["seen"].values()), [[[1, 5]]])
        self.assertEqual(st2["gated"], {"a|1|2": 1.0})

    def test_version_single_source(self):
        man = json.loads((ADDON / "addon.json").read_text(encoding="utf-8"))
        self.assertEqual(sr.VERSION, man["version"])
        self.assertEqual(sr.version(), man["version"])

    def test_why(self):
        p = self.biglog()
        os.environ["SR_SESSION"] = "whys"
        g = sr.gate_decision({"session": "whys", "cwd": self.cwd, "command": f"cat {p}"}, self.cfg)
        self.assertTrue(g)
        self.assertIsNone(sr.gate_decision({"session": "whys", "cwd": self.cwd, "command": f"cat {p}"}, self.cfg))
        os.environ["SR_SESSION"] = "whys2"
        sr.gate_decision({"session": "whys2", "cwd": self.cwd, "command": f"cat {p}"}, self.cfg)
        sr.gate_decision({"session": "whys2", "cwd": self.cwd, "command": "sr look big.log"}, self.cfg)
        sr.gate_decision({"session": "whys2", "cwd": self.cwd, "command": f"cat {p}"}, self.cfg)
        t2, d2 = sr.why_data(self.cwd, self.cfg)
        self.assertEqual(d2["last_outcome"]["outcome"], "followed")
        self.assertIn("outcome: followed", t2)
        os.environ["SR_SESSION"] = "whys"
        t, d = sr.why_data(self.cwd, self.cfg)
        self.assertEqual(d["session"], "whys")
        self.assertEqual(d["redirects"], 1)
        self.assertEqual(d["last_outcome"]["outcome"], "retried")
        self.assertIn("outcome: retried", t)
        self.assertNotIn("no session", t)


class CliTests(Base):
    def test_json_every_verb(self):
        p = self.biglog()
        for args in (["look", str(p), "--json"], ["map", str(p), "--json"], ["slice", str(p), "1", "3", "--json"],
                     ["find", str(p), "line 7", "--json"], ["near", str(p), "7", "--json"],
                     ["tail", str(p), "2", "--json"], ["tune", "--json"], ["stats", "--json"],
                     ["mode", "--json"], ["why", "--json"]):
            r = self.cli(*args)
            self.assertEqual(r.returncode, 0, (args, r.stderr))
            data = json.loads(r.stdout)
            self.assertIsInstance(data, dict, args)
        r = self.cli("run", "--json", "echo hi")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout)["exit"], 0)

    def test_exit_codes(self):
        self.assertEqual(self.cli("slice", "nope.txt", "1", "2").returncode, 2)
        self.assertEqual(self.cli("find", str(self.write("x.txt", "a" + NL)), "x", "--regex").returncode, 0)
        self.assertEqual(self.cli("find", str(self.write("y.txt", "a" + NL)), "[", "--regex").returncode, 2)
        self.assertEqual(self.cli("frobnicate").returncode, 2)
        self.assertEqual(self.cli("run", "exit 7").returncode, 7)
        self.assertEqual(self.cli("version").returncode, 0)


class RunTests(Base):
    def test_run_timeout(self):
        cmd = "'" + sys.executable + "' -c 'import time; time.sleep(20)'"
        t, code, d = sr.run_data(cmd, self.cwd, 1, 1, self.cfg, timeout=1)
        self.assertEqual(code, 124)
        self.assertTrue(d["timed_out"])
        self.assertIn("TIMED OUT", t)

    def test_run_saves_full_output(self):
        t, code, d = sr.run_data("echo a && echo b && echo c", self.cwd, 1, 1, self.cfg)
        self.assertEqual(code, 0)
        self.assertTrue(Path(d["saved"]).is_file())
        self.assertEqual(d["lines"], 3)
        self.assertEqual(d["omitted"], 1)
        self.assertIn("full output kept out of context", t)



class CwdTests(Base):
    def test_cli_uses_real_cwd_not_stale_pwd(self):
        self.write("note.txt", "alpha" + NL + "beta" + NL)
        env = dict(os.environ)
        env["PWD"] = str(Path(self.tmp).anchor)  # stale PWD pointing elsewhere
        p = subprocess.run([sys.executable, SR_PY, "look", "note.txt"], cwd=self.cwd, capture_output=True,
                           text=True, encoding="utf-8", env=env, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("note.txt", p.stdout)


class ConsoleEncodingTests(Base):
    def test_look_output_survives_non_utf8_console(self):
        self.write("note.txt", "alpha" + NL + "beta" + NL)
        env = dict(os.environ, PYTHONIOENCODING="cp1252")
        p = subprocess.run([sys.executable, SR_PY, "look", "note.txt"], cwd=self.cwd, capture_output=True,
                           text=True, encoding="utf-8", env=env, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("≈", p.stdout)


if __name__ == "__main__":
    unittest.main()
