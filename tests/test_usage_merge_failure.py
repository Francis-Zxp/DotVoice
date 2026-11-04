"""Recovery after a real file-write failure; no user files or devices are used."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bridge.usage import UsageLedger


class UsageMergeFailureTests(unittest.TestCase):
    def test_failed_merge_is_retried_after_restart_without_losing_or_doubling_counts(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'usage.json'
            recovered = Path(folder) / 'usage-recovered.json'
            for file, sessions in ((path, 20), (recovered, 5)):
                file.write_text(json.dumps({'version': 1, 'active': None, 'cycles': [],
                    'totals': {'observed': 0, 'armed': 0, 'recording': 0, 'sessions': sessions}}),
                    encoding='utf-8')
            before = path.read_bytes()
            with patch.object(Path, 'replace', side_effect=PermissionError(32, 'sharing violation')):
                failed = UsageLedger(path)
            self.assertEqual(path.read_bytes(), before)
            self.assertIn('未并入', failed.warning)
            self.assertTrue(recovered.exists(), 'a failed save must leave the recovery eligible for retry')
            # Records of this run must not include an uncommitted merge, or the next run doubles it.
            failed.completed()
            failed.save()
            self.assertEqual(UsageLedger(path).data['totals']['sessions'], 26)
            self.assertEqual(UsageLedger(path).data['totals']['sessions'], 26)

    def test_failed_commit_and_rename_keeps_merge_dirty_for_the_next_save(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'usage.json'
            recovered = Path(folder) / 'usage-recovered.json'
            for file, sessions in ((path, 20), (recovered, 5)):
                file.write_text(json.dumps({'version': 1, 'active': None, 'cycles': [],
                    'totals': {'observed': 0, 'armed': 0, 'recording': 0, 'sessions': sessions}}),
                    encoding='utf-8')
            rename = Path.rename

            def cannot_restore(file, target):
                if Path(target) == recovered:
                    raise PermissionError(32, 'recovery busy')
                return rename(file, target)

            with patch.object(Path, 'rename', cannot_restore), patch.object(
                    Path, 'replace', side_effect=PermissionError(32, 'sharing violation')):
                ledger = UsageLedger(path)
            self.assertTrue(ledger.dirty)
            self.assertIn('尚未保存', ledger.warning)
            ledger.save()
            self.assertEqual(ledger.warning, '')
            self.assertEqual(UsageLedger(path).data['totals']['sessions'], 25)


if __name__ == '__main__':
    unittest.main()
