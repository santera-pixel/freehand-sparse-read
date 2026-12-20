"""Run with: python tests/test_srlib.py  (or `sr selftest`).

The suite lives in srlib.selftest(); it uses temp SR_HOME/FREEHAND_HOME so it never touches real state.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import srlib  # noqa: E402


class SparseReadSelftest(unittest.TestCase):
    def test_selftest_passes(self):
        out = srlib.selftest()
        self.assertTrue(out.startswith("selftest OK"), out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
