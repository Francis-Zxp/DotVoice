"""0.14.12: the whole install.ps1 under Windows PowerShell 5.1, on temp folders. A02: an upgrade deleted
whatever somebody kept in the old installation folder. A23: a package unpacked into %LOCALAPPDATA%\\Programs
moved its own files away before it copied them.

0.14.14: the shortcuts need no particular system language. The folders here have letters of several
scripts, which no Windows code page but UTF-8 holds together, so a call that goes through the code page
fails on every PC and not only on an English one.

Nothing of this PC is touched: the program folder, the shortcut folder and the user's data folder are
temp ones, the registry calls and the process list are replaced."""
import base64
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
POWERSHELL = shutil.which('powershell.exe')
MODULES = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'WindowsPowerShell', 'v1.0', 'Modules')
# Functions win over cmdlets: no registry write, and no DotVoice running on this PC stops the test.
STUBS = r'''
function New-ItemProperty { }
function Get-Process { }
function New-Item {
    param($ItemType, $Path, [switch]$Force, $Value)
    if ("$Path" -like 'HKCU:*') { return }
    Microsoft.PowerShell.Management\New-Item @PSBoundParameters
}
'''
REPLACED = (
    ("$programs = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Programs'", '$programs = $env:DV_PROGRAMS'),
    ("foreach ($folder in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs')))", 'foreach ($folder in @($env:DV_LINKS))'),
)


def payload(folder, version, files=('DotVoice.exe', 'core/dotvoice-core.exe', 'core/_internal/lib.txt', 'README.md'), manifest=True):
    entries = []
    for name in files:
        path = Path(folder, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'{name} {version}', encoding='utf-8')
        entries.append({'path': name, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
    if manifest:
        Path(folder, 'installed-files.json').write_text(json.dumps(entries), encoding='utf-8')


def powershell(script, **variables):
    return subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', '-EncodedCommand', base64.b64encode(script.encode('utf-16-le')).decode()],
                          capture_output=True, timeout=120, env={**os.environ, 'PSModulePath': MODULES, **variables})


def tree(folder):
    return sorted(p.relative_to(folder).as_posix() for p in Path(folder).rglob('*') if p.is_file())


@unittest.skipUnless(POWERSHELL, 'needs Windows PowerShell 5.1')
class UpgradeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(os.path.realpath(folder.name), 'é 한글 点声')
        self.base.mkdir()
        self.programs, self.links, self.data, self.package = (self.base / name for name in ('Programs', 'links', 'data', 'package'))
        for path in (self.programs, self.links, self.data, self.package):
            path.mkdir()
        self.target = self.programs / 'DotVoice'

    def install(self, package=None, stubs=''):
        package = package or self.package
        script = (ROOT / 'installer/install.ps1').read_text(encoding='utf-8-sig')
        for old, new in REPLACED:
            self.assertEqual(script.count(old), 1, old)
            script = script.replace(old, new)
        marker = "$ErrorActionPreference = 'Stop'\n"
        self.assertIn(marker, script)
        (package / 'install.ps1').write_text(script.replace(marker, marker + STUBS + stubs, 1), encoding='utf-8-sig')
        return subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(package / 'install.ps1'), '-Silent'],
                              capture_output=True, timeout=120, env={**os.environ, 'PSModulePath': MODULES, 'LOCALAPPDATA': str(self.data),
                                                                     'DV_PROGRAMS': str(self.programs), 'DV_LINKS': str(self.links)})

    def installed(self, result, version='new'):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(tree(self.target), ['DotVoice.exe', 'README.md', 'core/_internal/lib.txt', 'core/dotvoice-core.exe',
                                             'installed-files.json', 'installed.json'])
        self.assertEqual((self.target / 'DotVoice.exe').read_text(encoding='utf-8'), f'DotVoice.exe {version}')
        self.assertTrue((self.links / '点声 DotVoice.lnk').exists())

    def backups(self):
        return [p for p in self.programs.iterdir() if p.name.startswith('DotVoice-')]

    def test_files_somebody_kept_there_stay_and_are_named(self):
        payload(self.package / 'DotVoice', 'new')
        payload(self.target, 'old', ('DotVoice.exe', 'core/dotvoice-core.exe', 'core/_internal/gone.txt'))
        (self.target / 'installed.json').write_text('{}', encoding='utf-8')
        (self.target / '备忘.txt').write_text('我的东西', encoding='utf-8')
        (self.target / 'core' / '我的').mkdir()
        (self.target / 'core' / '我的' / 'a.txt').write_text('也是我的', encoding='utf-8')
        result = self.install()
        self.installed(result)
        kept, = self.backups()
        self.assertEqual(tree(kept), ['core/我的/a.txt', '备忘.txt'], "the old version's own files are gone, nothing else")
        self.assertIn(b'Other files kept', result.stdout)

    def test_an_ordinary_upgrade_leaves_nothing_behind(self):
        payload(self.package / 'DotVoice', 'new')
        payload(self.target, 'old', ('DotVoice.exe', 'core/dotvoice-core.exe', 'core/_internal/gone.txt'))
        (self.target / 'installed.json').write_text('{}', encoding='utf-8')
        (self.target / 'runtime' / 'smoke').mkdir(parents=True)
        (self.target / 'runtime' / 'smoke' / 'ui-smoke.json').write_text('{}', encoding='utf-8')
        result = self.install()
        self.installed(result)
        self.assertEqual(self.backups(), [])
        self.assertNotIn(b'Other files kept', result.stdout)

    def test_a_folder_without_a_list_of_its_files_is_kept_whole(self):
        payload(self.package / 'DotVoice', 'new')
        payload(self.target, 'old', ('DotVoice.exe', '不知道谁的.txt'), manifest=False)
        result = self.install()
        self.installed(result)
        kept, = self.backups()
        self.assertEqual(tree(kept), ['DotVoice.exe', '不知道谁的.txt'])

    def test_a_portable_copys_data_still_moves_to_the_users_folder(self):
        payload(self.package / 'DotVoice', 'new')
        payload(self.target, 'old')
        (self.target / 'runtime' / 'notes').mkdir(parents=True)
        (self.target / 'runtime' / 'prefs.json').write_text('{"mode": "notes"}', encoding='utf-8')
        self.installed(self.install())
        self.assertEqual(tree(self.data / 'DotVoice' / 'runtime'), ['prefs.json'])
        self.assertEqual(self.backups(), [])

    def test_a_failed_upgrade_brings_the_old_version_back_past_a_held_file(self):
        # A scanner holds a new file while the registry step fails: up to 0.14.15 the old version stayed in
        # its backup folder and the message named the held file, not the reason.
        hold = ("function New-ItemProperty { $global:held = [IO.File]::Open((Join-Path $target 'README.md'), 'Open', 'Read', 'Read'); throw 'registry refused' }\n"
                "function Start-Sleep { %s }\n")
        payload(self.package / 'DotVoice', 'new')
        for released, sleep in ((True, '$global:held.Dispose()'), (False, '')):
            with self.subTest(released=released):
                payload(self.target, 'old')
                result = self.install(stubs=hold % sleep)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b'registry refused', result.stdout + result.stderr)
                backup = [p for p in self.backups() if p.name.startswith('DotVoice-backup-')]
                old, = [self.target] if released else backup
                self.assertEqual((old / 'DotVoice.exe').read_text(encoding='utf-8'), 'DotVoice.exe old')
                self.assertEqual(len(backup), 0 if released else 1)

    # -- 0.14.14: the shortcuts ------------------------------------------------------------------------------
    def shortcut(self, change=''):
        """What the shortcut says, read by the shell itself."""
        result = powershell("$ErrorActionPreference = 'Stop'; [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)\n"
                            "$link = (New-Object -ComObject Shell.Application).Namespace($env:DV_LINKS).ParseName('点声 DotVoice.lnk').GetLink\n"
                            f"{change}\n$icon = ''; [void]$link.GetIconLocation([ref]$icon)\n"
                            "ConvertTo-Json @{ target = $link.Path; folder = $link.WorkingDirectory; icon = $icon; text = $link.Description; show = $link.ShowCommand }",
                            DV_LINKS=str(self.links))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_the_shortcut_needs_no_chinese_system(self):
        # WScript.Shell goes through the system's code page: on an English or Korean Windows it could not save
        # "点声 DotVoice.lnk", and the installer took everything back.
        payload(self.package / 'DotVoice', 'new')
        self.installed(self.install())
        exe = str(self.target / 'DotVoice.exe')
        self.assertEqual(self.shortcut(), {'target': exe, 'folder': str(self.target), 'icon': exe, 'text': '点声 · 语音输入与设备', 'show': 1})

    def test_an_upgrade_keeps_what_the_user_set_on_the_shortcut(self):
        payload(self.package / 'DotVoice', 'old')
        self.installed(self.install(), 'old')
        self.shortcut("$link.ShowCommand = 7; $link.SetIconLocation('C:\\Windows\\explorer.exe', 0); $link.Save()")
        payload(self.package / 'DotVoice', 'new')
        self.installed(self.install())
        after = self.shortcut()
        self.assertEqual((after['show'], after['icon']), (7, str(self.target / 'DotVoice.exe')))

    def test_a_place_without_a_shortcut_does_not_undo_the_installation(self):
        payload(self.package / 'DotVoice', 'new')
        self.links.rmdir()   # a desktop on a drive that is not there; a protected one refuses the same way
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.target / 'DotVoice.exe').read_text(encoding='utf-8'), 'DotVoice.exe new')
        self.assertIn(b'No shortcut in', result.stdout)
        self.assertEqual([p.name for p in self.programs.iterdir()], ['DotVoice'])

    def test_the_uninstaller_finds_the_shortcut_again(self):
        payload(self.package / 'DotVoice', 'new')
        self.installed(self.install())
        script = (ROOT / 'installer/uninstall.ps1').read_text(encoding='utf-8-sig')
        loop = script[script.index('foreach ($folder in @('):script.index("Remove-Item -LiteralPath 'HKCU:")]
        self.assertEqual(loop.count(REPLACED[1][0]), 1)
        loop = "$ErrorActionPreference = 'Stop'\n" + loop.replace(*REPLACED[1])
        shutil.rmtree(self.target)   # as in a real run: the program's files are gone by then
        other = powershell(loop.replace('$expected', "'C:\\elsewhere'"), DV_LINKS=str(self.links))
        self.assertEqual((other.returncode, tree(self.links)), (0, ['点声 DotVoice.lnk']), "another copy's shortcut stays")
        ours = powershell(loop.replace('$expected', '$env:DV_TARGET'), DV_LINKS=str(self.links), DV_TARGET=str(self.target))
        self.assertEqual((ours.returncode, tree(self.links)), (0, []), ours.stdout + ours.stderr)

    def test_a_package_unpacked_into_the_programs_folder_installs_in_place(self):
        payload(self.target, 'new')   # the package's own DotVoice\ is the folder it installs to
        self.installed(self.install(self.programs))
        self.assertEqual(self.backups(), [])


@unittest.skipUnless(POWERSHELL, 'needs Windows PowerShell 5.1')
class TidepoolControlTests(unittest.TestCase):
    def test_a_newer_receiver_is_never_replaced_by_the_packages_older_one(self):
        result = subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File',
                                 str(ROOT / 'tests/test_install_control.ps1')], capture_output=True, timeout=120,
                                env={**os.environ, 'PSModulePath': MODULES})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(b'4 version cases passed', result.stdout)


if __name__ == '__main__':
    unittest.main()
