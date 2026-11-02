"""Offline protected-copy tests. Only parsed function ASTs run, with system effects mocked."""
import os
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
POWERSHELL = shutil.which("powershell.exe")
# Windows PowerShell's own modules, as DotVoice launches it (sanitize_command).
MODULES = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0", "Modules")


class ProtectedInstallerTests(unittest.TestCase):
    def test_powershell_encoding_and_line_endings(self):
        for name in ("install.ps1", "uninstall.ps1", "protected-copy.ps1"):
            data = (ROOT / "installer" / name).read_bytes()
            self.assertTrue(data.startswith(b"\xef\xbb\xbf"), name)
            self.assertEqual(data.count(b"\n"), data.count(b"\r\n"), name)

    def test_helper_is_available_for_embedding(self):
        helper = ROOT / "installer" / "protected-copy.ps1"
        self.assertTrue(helper.is_file(), "The protected-copy transaction is missing")
        source = helper.read_text(encoding="utf-8-sig")
        self.assertIn("function Invoke-DotVoiceProtectedCopy", source)
        self.assertNotIn("$env:ProgramFiles", source)
        self.assertNotIn("$env:LOCALAPPDATA", source)

    def test_uninstall_removes_protected_copy_in_same_elevated_operation(self):
        source = (ROOT / "installer" / "uninstall.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("@('--elevation-task', 'uninstall', $sid)", source)
        self.assertIn("-Verb RunAs", source)
        self.assertNotIn("/Delete /TN", source)

    @unittest.skipUnless(POWERSHELL, "needs Windows PowerShell 5.1")
    def test_the_real_helper_reads_every_manifest_entry(self):
        # Wrapped in @(), Windows PowerShell 5.1 saw the whole manifest as one entry and every
        # installation failed verification (0.13.0). Unmocked, on a temp fixture only.
        # Run from PowerShell 7, an inherited PSModulePath loads its modules and Get-FileHash is missing.
        result = subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(ROOT / "tests" / "test_wp13_protected_manifest.ps1")],
            capture_output=True, timeout=120, env={**os.environ, "PSModulePath": MODULES},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(POWERSHELL, "needs Windows PowerShell 5.1")
    def test_mocked_protected_copy_functions(self):
        result = subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(ROOT / "tests" / "test_wp13_elevation_installer.ps1")],
            capture_output=True, timeout=120, env={**os.environ, "PSModulePath": MODULES},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(b"offline protected-copy cases passed", result.stdout)

    @unittest.skipUnless(POWERSHELL, "needs Windows PowerShell 5.1")
    def test_the_real_helper_on_this_pc_and_a_rehearsed_copy(self):
        # 0.13.1 - 0.14.0 refused every PC (Program Files' app-package rules have no account name)
        # and only mocked descriptors were tested. This PC's folders are read, never changed; the
        # copy is rehearsed in a temp folder without elevation.
        result = subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(ROOT / "tests" / "test_wp13_protected_copy_live.ps1")],
            capture_output=True, timeout=300, env={**os.environ, "PSModulePath": MODULES},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(b"live protected-copy cases passed", result.stdout)


if __name__ == "__main__":
    unittest.main()
