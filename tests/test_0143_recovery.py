"""Recovery boundary checks in real Windows PowerShell 5.1; no installed app changes."""
import os
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
POWERSHELL = shutil.which("powershell.exe")
MODULES = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0", "Modules")


class RecoveryBoundaryTests(unittest.TestCase):
    @unittest.skipUnless(POWERSHELL, "needs Windows PowerShell 5.1")
    def test_ordinary_consent_helper_does_not_block_protected_idle(self):
        result = subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(ROOT / "tests" / "test_0143_recovery.ps1")],
            capture_output=True, timeout=30, env={**os.environ, "PSModulePath": MODULES},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(b"Windows PowerShell 5.1 recovery cases passed", result.stdout)

    @unittest.skipUnless(POWERSHELL, "needs Windows PowerShell 5.1")
    def test_trusted_ui_marker_and_same_version_enable_replaces_temp(self):
        result = subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(ROOT / "tests" / "test_0143_ui_marker_stage.ps1")],
            capture_output=True, timeout=30, env={**os.environ, "PSModulePath": MODULES},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(b"UI marker stage cases passed under Windows PowerShell 5.1", result.stdout)


if __name__ == "__main__":
    unittest.main()
