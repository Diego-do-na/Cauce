"""End-to-end smoke test for the offline coordination benchmark."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class BaselineTest(unittest.TestCase):
    def measure(self, *args):
        script = Path(__file__).resolve().with_name("baseline.py")
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "result.json"
            subprocess.run([sys.executable, script, *args, "--output", output],
                           cwd=directory, check=True, timeout=90)
            return json.loads(output.read_text(encoding="utf-8"))

    def test_local_cycle(self):
        result = self.measure()
        self.assertGreater(result["prompt_chars"], 0)
        self.assertEqual(result["prompt_tokens_approx"], result["prompt_chars"] / 4)
        self.assertEqual(result["script_invocations"], 3)
        timings = result["latency_ms"]
        self.assertEqual(set(timings), {"claim_task.py", "agent_cmd.py", "finish_task.py"})
        for elapsed in timings.values():
            self.assertGreater(elapsed, 0)

    def test_v3_cycle(self):
        result = self.measure("--v3")
        historical = json.loads(Path(__file__).with_name("baseline.json").read_text())
        self.assertEqual(result["task"], historical["task"])
        self.assertGreater(result["prompt_chars"], 0)
        self.assertLessEqual(result["prompt_chars"], 8000)
        self.assertEqual(result["prompt_tokens_approx"], result["prompt_chars"] / 4)
        self.assertEqual(result["tool_invocations"], 2)
        self.assertEqual(result["script_invocations"], 2)
        calls = result["tool_latency_ms"]
        scripts = result["latency_ms"]
        self.assertEqual(set(calls), {"next_task", "finish"})
        self.assertEqual(set(scripts), {"claim_task.py", "finish_task.py"})
        for tool, script in [("next_task", "claim_task.py"), ("finish", "finish_task.py")]:
            self.assertGreater(scripts[script], 0)
            self.assertGreaterEqual(calls[tool], scripts[script])


if __name__ == "__main__":
    unittest.main()
