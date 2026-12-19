"""End-to-end smoke test for the offline coordination benchmark."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class BaselineTest(unittest.TestCase):
    def test_local_cycle(self):
        script = Path(__file__).resolve().with_name("baseline.py")
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "result.json"
            subprocess.run([sys.executable, script, "--output", output],
                           cwd=directory, check=True, timeout=90)
            result = json.loads(output.read_text(encoding="utf-8"))

        self.assertGreater(result["prompt_chars"], 0)
        self.assertEqual(result["prompt_tokens_approx"], result["prompt_chars"] / 4)
        self.assertEqual(result["script_invocations"], 3)
        timings = result["latency_ms"]
        self.assertEqual(set(timings), {"claim_task.py", "agent_cmd.py", "finish_task.py"})
        for elapsed in timings.values():
            self.assertGreater(elapsed, 0)


if __name__ == "__main__":
    unittest.main()
