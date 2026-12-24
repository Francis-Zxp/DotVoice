"""0.14.13: what the 2026-12-11 check found, each against the code path it repairs.

- A: with no receiver plugged in, the voice connected its engine every five seconds (OpenLess paired
  and dropped DotVoice all day, its log grew by megabytes). Now only the settings are checked.
- B: OpenLess 2.0.5 moved preferences.json and dictionary.json into openless.sqlite3. DotVoice lost
  the Doubao hotwords and said remote input was off. Now the database is read (read-only).
- C: a Doubao 403 was always "API Key 不正确", also when the free trial had run out.
- F1, F3-F5, F7, F8: from the blind review of the 0.14.12 source (gpt-6.2-astra), verified here.

Everything runs on fakes or temporary files: nothing is typed, recorded, copied or sent."""
from collections import OrderedDict
import ctypes
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

from bridge import notes as notes_module, rpc  # noqa: E402
from bridge.backend import OpenLessBackend  # noqa: E402
from bridge.core import Core  # noqa: E402
from bridge.elevation import UipiWatch, kept_message  # noqa: E402
from bridge.engines import volc  # noqa: E402
from bridge.engines.cloud import CloudBackend  # noqa: E402
from bridge.fast_insert import KEYEVENTF_KEYUP, OpenLessSettings, type_text  # noqa: E402
from bridge.notes import NoteStore  # noqa: E402
from bridge.openless_store import OpenLessStore  # noqa: E402
from core_fakes import make_core  # noqa: E402
from test_bridge import FakeBackend, event, wait_for  # noqa: E402
from test_engines import FakeASR, drain  # noqa: E402
from test_pv60_standby import Case as TwoPenCase  # noqa: E402

# The part of OpenLess 2.0.5's schema (migrations/0001_init.sql) that DotVoice reads.
SCHEMA = """
CREATE TABLE store_document (name TEXT PRIMARY KEY, payload TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
                             updated_at_ms INTEGER NOT NULL);
CREATE TABLE dictionary_entry (id TEXT PRIMARY KEY, seq INTEGER NOT NULL, phrase TEXT NOT NULL, phrase_key TEXT NOT NULL,
                               enabled INTEGER NOT NULL, hits INTEGER NOT NULL, note TEXT, created_at TEXT,
                               payload TEXT NOT NULL);
"""


def typed_text(batches):
    units = [scan for batch in batches for _, scan, flags in batch if not flags & KEYEVENTF_KEYUP]
    return b''.join(unit.to_bytes(2, 'little') for unit in units).decode('utf-16-le')


# -- A: no pen, no engine ----------------------------------------------------------------------
class NoPenEngineTests(TwoPenCase):
    def waiting(self):
        return [value for kind, value in self.notified if kind == 'state' and value.get('waiting') == 'pen']

    def looks(self, control, count=3):
        for _ in range(count):   # the loop's five-second looks
            control.last_retry = 0
            time.sleep(.3)

    def test_no_pen_never_connects_the_engine(self):
        self.backend.preflight = lambda: self.backend.calls.append('preflight')   # as OpenLess has
        control = self.controller(pv60=False, baseus=False, arm=False)
        control.command('arm')
        wait_for(lambda: control.waiting == 'pen')
        self.looks(control)
        self.assertNotIn('connect', self.backend.calls)
        self.assertEqual(self.backend.calls.count('preflight'), 1)
        self.assertEqual(len(self.waiting()), 1, 'said once, not again at every look')
        self.assertTrue(control.want_armed)

    def test_an_engine_without_a_settings_check_is_asked_once_not_every_five_seconds(self):
        control = self.controller(pv60=False, baseus=False, arm=False)
        control.command('arm')
        wait_for(lambda: control.waiting == 'pen')
        self.looks(control)
        self.assertEqual(self.backend.calls.count('connect'), 1)

    def test_only_the_engine_settings_are_checked(self):
        checked = []
        self.backend.preflight = lambda: checked.append(True)
        control = self.controller(pv60=False, baseus=False, arm=False)
        control.command('arm')
        wait_for(lambda: control.waiting == 'pen')
        self.assertEqual(checked, [True])
        self.assertNotIn('connect', self.backend.calls)

    def test_settings_the_engine_refuses_are_still_an_error(self):
        def refuse():
            raise RuntimeError('OpenLess 的远程输入已关闭，请在其设置中开启')
        self.backend.preflight = refuse
        control = self.controller(pv60=False, baseus=False, arm=False)
        control.command('arm')
        wait_for(lambda: control.phase == 'error')
        self.assertIn('远程输入已关闭', control.message)
        self.assertNotIn('connect', self.backend.calls)

    def test_the_engine_connects_once_a_pen_is_here(self):
        self.backend.preflight = lambda: self.backend.calls.append('preflight')
        control = self.controller(pv60=False, baseus=False, arm=False)
        control.command('arm')
        wait_for(lambda: control.waiting == 'pen')
        control.receivers(True, None)
        control.last_retry = 0
        wait_for(lambda: control.phase == 'idle')
        self.assertEqual(self.backend.calls.count('connect'), 1)
        self.assertIsNone(control.waiting)


class OpenLessPreflightTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.pin = self.base / 'pin.txt'

    def backend(self):
        return OpenLessBackend(pin_file=self.pin, preferences_file=self.base / 'preferences.json')

    def test_it_opens_nothing(self):
        self.pin.write_text('123456')
        with mock.patch('bridge.backend.websocket.create_connection') as connect:
            self.backend().preflight()
        connect.assert_not_called()

    def test_it_refuses_what_connect_would(self):
        with self.assertRaisesRegex(RuntimeError, '未找到 OpenLess 配对信息'):
            self.backend().preflight()
        self.pin.write_text('123456')
        (self.base / 'preferences.json').write_text('{"remoteInputEnabled": false}')
        with self.assertRaisesRegex(RuntimeError, '已关闭'):
            self.backend().preflight()


# -- B: OpenLess 2.0.5 keeps its settings in SQLite ---------------------------------------------------
class OpenLessStoreTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)

    def database(self, prefs=None, words=(), running=False):
        """OpenLess's database. `running`: its writer stays open, so the WAL holds the newest data."""
        connection = sqlite3.connect(self.base / 'openless.sqlite3')
        connection.execute('PRAGMA journal_mode=WAL')
        connection.executescript(SCHEMA)
        if prefs is not None:
            connection.execute("INSERT INTO store_document VALUES ('preferences.json', ?, 0, 0)", (json.dumps(prefs),))
        for seq, (phrase, enabled, hits) in enumerate(words):
            connection.execute('INSERT INTO dictionary_entry VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?)',
                               (f'id{seq}', seq, phrase, phrase, int(enabled), hits, '2026-12-01T00:00:00Z', '{}'))
        connection.commit()
        if running:
            self.addCleanup(connection.close)
            return connection
        connection.close()   # the last connection: checkpointed, its -wal and -shm removed
        return None

    def test_openless_closed_its_database_is_read_and_nothing_is_created_beside_it(self):
        self.database({'remoteInputEnabled': True, 'remoteInputPort': 9443})
        before = sorted(os.listdir(self.base))
        store = OpenLessStore(self.base)
        self.assertEqual(store.preferences()['remoteInputPort'], 9443)
        self.assertEqual(sorted(os.listdir(self.base)), before, 'no -wal / -shm left in its folder')
        self.assertTrue(store.exists())

    def test_openless_running_what_it_just_wrote_is_seen(self):
        writer = self.database({'remoteInputEnabled': True, 'remoteInputPort': 8443}, running=True)
        store = OpenLessStore(self.base)
        self.assertEqual(store.preferences()['remoteInputPort'], 8443)
        writer.execute("UPDATE store_document SET payload = ? WHERE name = 'preferences.json'",
                       (json.dumps({'remoteInputEnabled': True, 'remoteInputPort': 9443}),))
        writer.commit()   # still in its WAL
        self.assertEqual(store.preferences()['remoteInputPort'], 9443)

    def test_the_database_wins_over_a_left_over_json(self):
        self.database({'remoteInputPort': 9443})
        (self.base / 'preferences.json').write_text(json.dumps({'remoteInputPort': 8443}))
        self.assertEqual(OpenLessStore(self.base).preferences()['remoteInputPort'], 9443)

    def test_an_older_openless_is_still_read_from_its_json(self):
        (self.base / 'preferences.json').write_text(json.dumps({'remoteInputPort': 8443}))
        (self.base / 'dictionary.json').write_text(json.dumps([{'phrase': '王涛', 'enabled': True, 'hits': 2}]),
                                                   encoding='utf-8')
        store = OpenLessStore(self.base)
        self.assertEqual(store.preferences()['remoteInputPort'], 8443)
        self.assertEqual(OpenLessSettings(self.base).hotwords(), ['王涛'])

    def test_hotwords_come_from_the_database(self):
        self.database({}, words=[('模块度', True, 3), ('轮廓系数', True, 9), ('停用的词', False, 50)])
        self.assertEqual(OpenLessSettings(self.base).hotwords(), ['轮廓系数', '模块度'])

    def test_hotwords_are_read_again_only_when_the_database_changes(self):
        self.database({}, words=[('模块度', True, 3)])
        settings = OpenLessSettings(self.base)
        self.assertEqual(settings.hotwords(), ['模块度'])
        with mock.patch.object(OpenLessStore, '_db_dictionary', side_effect=AssertionError('read again')):
            self.assertEqual(settings.hotwords(), ['模块度'])

    def test_a_damaged_database_is_no_settings_and_keeps_the_last_hotwords(self):
        self.database({'remoteInputPort': 9443}, words=[('模块度', True, 3)])
        settings = OpenLessSettings(self.base)
        self.assertEqual(settings.hotwords(), ['模块度'])
        (self.base / 'openless.sqlite3').write_bytes(b'not a database' * 100)
        self.assertIsNone(settings.store.preferences())
        self.assertEqual(settings.hotwords(), ['模块度'])

    def test_the_engine_and_its_status_read_the_database(self):
        self.database({'remoteInputEnabled': True, 'remoteInputPort': 9443})
        pin = self.base / 'remote-input-pin.txt'
        pin.write_text('482913')
        backend = OpenLessBackend(pin_file=pin, preferences_file=self.base / 'preferences.json')
        self.assertEqual(backend.endpoint(), 'wss://127.0.0.1:9443/ws')
        offline = mock.patch('bridge.backend.websocket.create_connection', side_effect=OSError('no network in tests'))
        offline.start()
        self.addCleanup(offline.stop)
        (self.base / 'core').mkdir()
        core = make_core(self.base / 'core', backend)
        self.addCleanup(core.close)
        core.process_names = lambda: {'openless.exe'}
        status = core.openless_status()
        self.assertEqual((status['installed'], status['remote_input'], status['port']), (True, True, 9443))
        self.assertNotIn('482913', json.dumps(status))
        writer = sqlite3.connect(self.base / 'openless.sqlite3')
        writer.execute("UPDATE store_document SET payload = '{\"remoteInputEnabled\": false}'")
        writer.commit()
        writer.close()
        self.assertFalse(core.openless_status()['remote_input'])
        with self.assertRaisesRegex(RuntimeError, '已关闭'):
            backend.endpoint()


# -- C: a Doubao 403 ------------------------------------------------------------------------------
class DoubaoRefusalTests(unittest.TestCase):
    def refusal(self, status, body='', headers=None):
        session = volc.VolcASR(api_key='test-api-key-0001').session(lambda event: None)
        return session.handshake_error(status, body, headers or {})

    def test_a_403_is_not_called_a_wrong_key(self):
        message = self.refusal(403, '{"error":"some other reason"}')
        self.assertIn('试用额度', message)
        self.assertNotIn('API Key 不正确', message)
        self.assertIn('服务器：some other reason', message)

    def test_a_resource_not_granted_also_names_the_trial(self):
        message = self.refusal(403, '{"error":"[resource_id=volc.seedasr.sauc.duration] requested resource not granted"}')
        self.assertIn('未开通资源', message)
        self.assertIn('试用额度已用完', message)

    def test_the_servers_own_words_come_from_its_header_and_never_carry_a_key(self):
        message = self.refusal(403, '', {'X-Api-Message': 'quota exceeded for sk-abcdefghijklmnopqrstuvwxyz0123'})
        self.assertIn('额度已用完', message)
        self.assertIn('quota exceeded for …', message)
        self.assertNotIn('abcdefghijklmnopqrstuvwxyz', message)

    def test_a_401_is_still_the_key(self):
        self.assertIn('API Key 不正确', self.refusal(401, '{"error":"load grant: requested grant not found in SaaS storage"}'))


# -- F5: never typed into DotVoice's own window -----------------------------------------------------
class OwnWindowTests(unittest.TestCase):
    def cloud(self, own, sent):
        typer = UipiWatch(own={'elevated': False, 'can_elevate': True}, foreground=lambda: (0, 0)).guard_typer(
            lambda text, keep=None: type_text(text, sender=sent.append, pause=lambda seconds: None, keep=keep))
        backend = CloudBackend(FakeASR(final='你好'), None, inserter=typer, foreground=lambda: 101, own=own)
        self.addCleanup(backend.close)
        backend.connect()
        return backend

    def record(self, backend):
        backend.start()
        backend.feed(bytes(3200))
        backend.stop()   # a pen's stop key: no window known, as when DotVoice was in front
        return drain(backend)[-1]

    def test_dotvoice_in_front_gets_nothing_and_the_text_is_kept(self):
        sent = []
        result = self.record(self.cloud(lambda: True, sent))
        self.assertEqual((sent, result['not_typed'], result['text']), ([], 'own', '你好'))
        self.assertIn('点声自己的窗口', kept_message(True, reason='own'))

    def test_another_window_in_front_is_typed_into_as_before(self):
        sent = []
        result = self.record(self.cloud(lambda: False, sent))
        self.assertNotIn('not_typed', result)
        self.assertEqual(typed_text(sent), '你好')


# -- F7: a sentence the recogniser took back ----------------------------------------------------------
class WithdrawnTextTests(unittest.TestCase):
    def test_a_note_cut_short_keeps_only_what_was_still_shown(self):
        backend = CloudBackend(FakeASR(partials=('撤回的话', ''), error='与阿里云百炼的连接中断，本段未完成'), None,
                               inserter=lambda text: None)
        self.addCleanup(backend.close)
        backend.keep_heard = True
        backend.connect()
        backend.start()
        backend.feed(bytes(3200))
        backend.stop()
        events = drain(backend)
        self.assertEqual(events[-1]['kind'], 'error', events)
        self.assertNotIn('撤回的话', json.dumps(events[-1], ensure_ascii=False))


# -- E1-E3: from the blind review of the engines and the interface (a Claude sub-review) --------------------
class EngineAwayTests(TwoPenCase):
    def errors(self):
        return [value for kind, value in self.notified if kind == 'state' and value['phase'] == 'error']

    def test_the_same_failure_is_said_once_not_every_five_seconds(self):
        def away():
            raise RuntimeError('OpenLess 远程输入暂不可达；保持启用时将自动重连')
        self.backend.connect = away
        control = self.controller(pv60=False, arm=False)
        control.command('arm')
        wait_for(lambda: control.phase == 'error')
        for _ in range(3):
            control.last_retry = 0
            time.sleep(.3)
        self.assertEqual(len(self.errors()), 1, 'the capsule popped its red card at every re-arm')

        def other():
            raise RuntimeError('OpenLess 的远程输入已关闭，请在其设置中开启')
        self.backend.connect = other
        control.last_retry = 0
        wait_for(lambda: len(self.errors()) == 2)   # a different failure is said again
        self.assertIn('已关闭', self.errors()[-1]['message'])

    def test_a_recording_openless_cancelled_is_explained(self):
        from bridge.backend import CANCELLED
        self.backend.session_error = lambda event: bool(event.get('session_level'))
        control = self.controller(pv60=False)
        control.on_hid(event(0x76))
        wait_for(lambda: control.phase == 'recording')
        self.backend.incoming.put({'kind': 'error', 'message': CANCELLED, 'session_level': True, 'cancelled': True})
        wait_for(lambda: control.phase == 'idle')
        self.assertIn(CANCELLED, self.notices())
        self.assertEqual([value for kind, value in self.notified if kind == 'failed'], [], 'still no failure card')

    def test_a_cancel_after_the_app_was_told_to_stop_says_it_may_still_type(self):
        self.backend.external, self.backend.name, self.backend.discards = True, '闪电说', True
        self.backend.stop_sent = True   # (HotkeyBackend.stop_sent: its phase is 'done')
        control = self.controller(pv60=False)
        control.on_hid(event(0x76))
        wait_for(lambda: control.phase == 'recording')
        control.command('cancel')   # (the voice is armed again at once: the state is the record)
        said = lambda: [value['message'] for kind, value in self.notified  # noqa: E731
                        if kind == 'state' and value['phase'] == 'disconnected' and '本段' in value['message']]
        wait_for(said)
        self.assertIn('已收到结束指令，可能仍会输入文字', said()[-1])

    def test_the_hotkey_bridge_knows_when_its_stop_went_out(self):
        from bridge.engines import hotkey
        bridge = hotkey.HotkeyBackend(hotkey.get_profile('shandianshuo'), sender=lambda *args, **kwargs: None)
        self.assertTrue(bridge.discards)
        self.assertFalse(bridge.stop_sent)
        bridge.phase = 'done'
        self.assertTrue(bridge.stop_sent)


# -- R1: the elevated core never writes through a link in the user's folder ----------------------------------
class LinkedFolderTests(unittest.TestCase):
    """With 兼容管理员权限窗口 on, the core runs as administrator in %LOCALAPPDATA%\\DotVoice, a folder
    any program of the user's may change. Through a junction there it would write and rename files
    anywhere, as administrator, with no UAC prompt (0.14.12 had no guard)."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.elsewhere = self.base / 'elsewhere'
        self.elsewhere.mkdir()

    def junction(self, link):
        import _winapi
        _winapi.CreateJunction(str(self.elsewhere), str(link))

    def test_a_link_in_the_data_folder_stops_the_elevated_core(self):
        from bridge.protected_runtime import LinkedDataFolder, assert_plain_folders
        data = self.base / 'DotVoice'
        (data / 'runtime' / 'sounds').mkdir(parents=True)
        (data / 'runtime' / 'status.json').write_text('{}')
        assert_plain_folders(data)   # real folders and files: fine
        assert_plain_folders(self.base / 'not there yet')
        for link in (data / 'runtime' / 'notes', data / 'shell-icons'):
            self.junction(link)
            with self.assertRaises(LinkedDataFolder) as raised:
                assert_plain_folders(data)
            self.assertIn(link.name, str(raised.exception))
            self.assertIn('兼容管理员权限窗口', str(raised.exception))
            os.rmdir(link)   # the junction itself

    def test_the_guard_never_follows_a_junction_a_user_made(self):
        import subprocess
        (self.elsewhere / 'file.txt').write_text('secret')
        self.junction(self.base / 'link')
        # In a child process: the policy cannot be switched off again.
        script = ("import sys; sys.path.insert(0, sys.argv[2])\n"
                  "from bridge.protected_runtime import redirection_guard\n"
                  "path = sys.argv[1] + r'\\link\\file.txt'\n"
                  "assert open(path).read() == 'secret'\n"
                  "on = redirection_guard()\n"
                  "try:\n    open(path).read(); print('followed', on)\n"
                  "except OSError:\n    print('refused', on)\n")
        run = subprocess.run([sys.executable, '-c', script, str(self.base), str(ROOT)],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        if run.stdout.strip() == 'followed False':
            self.skipTest('this Windows has no RedirectionGuard (before Windows 11 22H2)')
        if ctypes.windll.shell32.IsUserAnAdmin():
            self.skipTest('an administrator made this link, and the guard trusts those (GitHub runs the tests as one)')
        self.assertEqual(run.stdout.strip(), 'refused True')


# -- F1, F8: notes the list can always show --------------------------------------------------------------
class NoteSizeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = NoteStore(folder.name)

    def test_an_edit_never_makes_a_note_the_list_cannot_show(self):
        note = self.store.add('原' * 3000)
        path = Path(self.store.directory, note['id'] + '.json')
        before = path.read_bytes()
        with mock.patch.object(notes_module, 'NOTE_MAX', 3000 * 3 * 2):
            with self.assertRaisesRegex(ValueError, '太长'):
                self.store.update(note['id'], '改' * 3000)
            self.store.update(note['id'], '改' * 100)   # a short one still saves
        self.assertNotEqual(path.read_bytes(), before)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['text'], '改' * 100)

    def test_a_long_first_note_beside_many_tags_still_arrives(self):
        limit = 40 << 10
        note = self.store.add('长' * ((limit - 3000) // 6))   # source and text: just under the limit together
        for i in range(400):
            other = self.store.add(f'短的笔记{i}')
            self.store.set_tags(other['id'], [f'标签{i}'])
        newest = Path(self.store.directory, note['id'] + '.json')
        data = json.loads(newest.read_text(encoding='utf-8'))
        data['created'] = time.time() + 60   # the newest: first in the list
        newest.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        core = types.SimpleNamespace(notes_store=self.store, note_pages=OrderedDict(), note_pages_lock=threading.Lock())
        with mock.patch('bridge.core.NOTE_MAX', limit), mock.patch('bridge.core.NOTES_PAGE', limit * 2 // 3):
            replies = [Core.notes(core)]
            while replies[-1].get('next'):
                replies.append(Core.notes(core, page=replies[-1]['next']))
        for reply in replies:
            size = len(json.dumps(reply, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
            self.assertLess(size, limit + (1 << 10), 'every reply fits')
        self.assertEqual(sum(len(reply['items']) for reply in replies), 401, 'every note arrives')
        self.assertEqual(len(replies[0]['tags']), 400)
        self.assertLess(len(json.dumps(replies[0], ensure_ascii=False)), rpc.MAX_OUTPUT)


if __name__ == '__main__':
    unittest.main()
