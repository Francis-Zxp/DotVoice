"""bridge.pv60_conflicts: naming programs that also drive the PV60 receiver, without false alarms.
Fake process lists; the one real lookup only reads this test's own process."""
import os
from pathlib import Path
import sys
import tempfile
import unittest

from bridge import pv60_conflicts
from bridge.pv60_conflicts import OFFICIAL, find, official


class FindTests(unittest.TestCase):
    def test_bridges_are_found_by_name_and_the_vendor_app_by_its_publisher(self):
        processes = [(1, 'V60PenBridge.exe'), (2, 'HanvonPenBridge_1.2.exe'), (3, 'RemoteBridgeHub.exe'),
                     (4, 'pen.exe'), (5, 'pen.exe'), (6, 'explorer.exe')]
        seen = []

        def inspect(pid):
            seen.append(pid)
            return r'D:\pen\pen.exe', {'CompanyName': 'DosMono', 'FileDescription': 'pen'}
        self.assertEqual(find(processes, inspect), ['V60PenBridge', 'HanvonPenBridge', 'RemoteBridgeHub', OFFICIAL])
        self.assertEqual(seen, [4], 'an Electron app runs several pen.exe; one is enough')
        self.assertEqual(find([(1, 'python.exe'), (2, 'Code.exe')], inspect), [])

    def test_a_program_merely_called_pen_is_not_the_vendor_app(self):
        others = [
            (r'C:\Program Files\Pen Tools\pen.exe', {'CompanyName': 'Pen Tools Inc', 'FileDescription': 'Pen'}),
            (r'D:\pen\pen.exe', {}),  # no version strings and no vendor SDK beside it
            (None, {}),               # its path could not be read
        ]
        for path, strings in others:
            self.assertFalse(official(path, strings), path)
            self.assertEqual(find([(9, 'pen.exe')], lambda pid: (path, strings)), [])
        self.assertTrue(official(None, {'CompanyName': '深圳双猴科技有限公司'}))
        self.assertTrue(official(r'E:\apps\x\pen.exe', {'LegalCopyright': 'Copyright DOSMONO'}))

    def test_without_version_strings_the_vendor_sdk_beside_it_decides(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / 'pen'
            sdk = folder / 'resources' / 'app' / 'static' / 'sdk'
            sdk.mkdir(parents=True)
            exe = str(folder / 'pen.exe')
            self.assertFalse(official(exe, {}))
            (sdk / 'kwma_x64.dll').write_bytes(b'')
            self.assertTrue(official(exe, {}))
            self.assertTrue(official(exe, {'FileDescription': 'pen'}), 'strings that do not say still count the SDK')
            elsewhere = Path(root) / 'tools'
            (elsewhere / 'resources' / 'app' / 'static' / 'sdk').mkdir(parents=True)
            (elsewhere / 'resources' / 'app' / 'static' / 'sdk' / 'kwma_x64.dll').write_bytes(b'')
            self.assertFalse(official(str(elsewhere / 'pen.exe'), {}), 'the install folder must be named like pen')

    def test_a_broken_lookup_names_nothing(self):
        def broken(pid):
            raise OSError('access denied')
        self.assertEqual(find([(4, 'pen.exe')], broken), [])


@unittest.skipUnless(sys.platform == 'win32', 'Windows process snapshot')
class SnapshotTests(unittest.TestCase):
    def test_the_snapshot_and_image_lookup_read_only_this_process(self):
        pids = dict(pv60_conflicts.snapshot())
        self.assertIn(os.getpid(), pids)
        self.assertTrue(pids[os.getpid()].lower().startswith('python'))
        path, strings = pv60_conflicts.image_info(os.getpid())
        self.assertTrue(path and Path(path).name.lower().startswith('python'), path)
        self.assertIsInstance(strings, dict)
        self.assertIsInstance(find(), list)


if __name__ == '__main__':
    unittest.main()
