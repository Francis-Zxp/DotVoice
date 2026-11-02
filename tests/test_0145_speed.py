"""Real Windows PowerShell 5.1 speed/cache checks within a project-only fixture."""
import os
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
POWERSHELL = shutil.which("powershell.exe")
MODULES = os.path.join(
    os.environ.get("SystemRoot", r"C:\Windows"),
    "System32", "WindowsPowerShell", "v1.0", "Modules",
)


class ProtectedSpeedTests(unittest.TestCase):
    @unittest.skipUnless(POWERSHELL, "needs Windows PowerShell 5.1")
    def test_real_quick_and_cached_verify(self):
        result = subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(ROOT / "tests/test_0145_speed.ps1")],
            capture_output=True, timeout=120,
            env={**os.environ, "PSModulePath": MODULES},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(b"speed cases passed under Windows PowerShell 5.1", result.stdout)


if __name__ == "__main__":
    unittest.main()
