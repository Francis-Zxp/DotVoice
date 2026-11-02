"""Agent capability and installer transaction checks; no real system mutations."""
import json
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


class AgentInstallerTests(unittest.TestCase):
    def test_agent_capability_is_bundled_before_manifest_hashing(self):
        self.assertEqual(
            json.loads((ROOT / "installer/agent.json").read_text(encoding="utf-8")),
            {"agent_protocol": 1},
        )
        source = (ROOT / "build.ps1").read_text(encoding="utf-8-sig")
        self.assertLess(source.index("'installer\\agent.json'"), source.index("tools\\install_manifest.py"))

    @unittest.skipUnless(POWERSHELL, "needs Windows PowerShell 5.1")
    def test_real_powershell_agent_capability_and_transactions(self):
        result = subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(ROOT / "tests/test_0144_agent_installer.ps1")],
            capture_output=True, timeout=60,
            env={**os.environ, "PSModulePath": MODULES},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(b"agent installer cases passed under Windows PowerShell 5.1", result.stdout)


if __name__ == "__main__":
    unittest.main()
