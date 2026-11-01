"""前端纯逻辑回归（需要本机 node；不可用时跳过并如实说明）。"""
from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


class FrontendLogicTest(unittest.TestCase):
    @unittest.skipUnless(NODE, "本机没有 node，跳过前端逻辑检查（不计为通过）")
    def test_pure_logic(self):
        proc = subprocess.run(
            [NODE, str(ROOT / "tests" / "frontend_check.mjs")],
            capture_output=True, text=True, timeout=180,
        )
        self.assertEqual(proc.returncode, 0, (proc.stdout or "") + (proc.stderr or ""))


if __name__ == "__main__":
    unittest.main()
