"""0.14.11: the fixes found by the 2026-11-24 audit (Codex gpt-6.2-astra, Gemini 4 Neon), each
against the code path it repairs."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bridge import backend as backend_module  # noqa: E402
from bridge import clipboard, core as core_module, rpc  # noqa: E402
from bridge.core import Core  # noqa: E402
from bridge.engines import dashscope  # noqa: E402
from bridge.engines.cloud import CloudBackend  # noqa: E402
from bridge.notes import NoteStore  # noqa: E402
from bridge.rpc import RpcServer  # noqa: E402
from bridge.tidepool import TidepoolAdapter  # noqa: E402
from test_engines import FakeASR, drain  # noqa: E402

# Read leniently, so that each test also runs (and fails on its own) against the code before the fix.
MAX_OUTPUT = getattr(rpc, 'MAX_OUTPUT', rpc.MAX_LINE - (64 << 10))
TOO_LARGE = getattr(rpc, 'TOO_LARGE', '内容过大（超过 1 MB），未能返回')


class OutputSizeTests(unittest.TestCase):
    """B01: a reply longer than the shell reads made it restart the core, again at every start."""

    def lines(self, out):
        return [json.loads(line) for line in out.getvalue().decode('utf-8').splitlines()]

    def test_an_over_long_reply_becomes_an_error_and_an_event_a_notice(self):
        out = io.BytesIO()
        server = RpcServer(io.BytesIO(), out, {'big': lambda: {'text': '字' * MAX_OUTPUT}, 'small': lambda: 'ok'})
        server._call(7, 'big', {})
        server._call(8, 'small', {})
        server.emit('huge', 'x' * MAX_OUTPUT)
        self.assertEqual(self.lines(out), [{'id': 7, 'error': TOO_LARGE}, {'id': 8, 'result': 'ok'},
                                           {'event': 'notice', 'data': '有一条消息过大（超过 1 MB），未能显示'}])
        self.assertTrue(all(len(line) < MAX_OUTPUT for line in out.getvalue().splitlines()))


# B01's note list (0.14.11: older notes as previews) and B03's log (0.14.11: proxy addresses without
# their login) were redone in 0.14.12: test_fix01412.py, NoteListTests and LogTests.


class ClipboardTests(unittest.TestCase):
    """B06: the clipboard was opened without an owner window (Windows documents that
    SetClipboardData then fails) and emptied before the text's memory was even allocated."""

    def fakes(self, set_ok=True, alloc_ok=True):
        log, memory = [], {}

        def alloc(flags, size):
            log.append(('alloc', size))
            if not alloc_ok:
                return 0
            memory['buffer'] = (clipboard.c.c_char * size)()
            return 77
        user32 = types.SimpleNamespace(
            CreateWindowExW=lambda *a: log.append(('window', a[1], a[8])) or 4242,
            DestroyWindow=lambda hwnd: log.append(('destroy', hwnd)),
            OpenClipboard=lambda owner: log.append(('open', owner)) or 1,
            EmptyClipboard=lambda: log.append(('empty',)) or 1,
            SetClipboardData=lambda fmt, handle: log.append(('set', handle)) or (handle if set_ok else None),
            CloseClipboard=lambda: log.append(('close',)) or 1)
        kernel32 = types.SimpleNamespace(
            GlobalAlloc=alloc,
            GlobalLock=lambda handle: clipboard.c.addressof(memory['buffer']),
            GlobalUnlock=lambda handle: log.append(('unlock',)),
            GlobalFree=lambda handle: log.append(('free', handle)))
        return user32, kernel32, log

    def test_the_text_is_ready_before_the_clipboard_opens_for_an_owner_window(self):
        user32, kernel32, log = self.fakes()
        with mock.patch.object(clipboard, 'user32', user32), mock.patch.object(clipboard, 'kernel32', kernel32):
            clipboard.copy_text('你好')
        names = [entry[0] for entry in log]
        self.assertLess(names.index('alloc'), names.index('open'))
        self.assertLess(names.index('unlock'), names.index('empty'))
        self.assertIn(('open', 4242), log, 'opened for its own (message-only) window')
        self.assertIn(('window', 'STATIC', clipboard.HWND_MESSAGE), log)
        self.assertEqual(names[-2:], ['close', 'destroy'])
        self.assertNotIn('free', names, 'the clipboard owns the memory now')

    def test_a_refused_set_frees_the_memory(self):
        user32, kernel32, log = self.fakes(set_ok=False)
        with mock.patch.object(clipboard, 'user32', user32), mock.patch.object(clipboard, 'kernel32', kernel32):
            with self.assertRaises(OSError):
                clipboard.copy_text('你好')
        self.assertIn(('free', 77), log)
        self.assertIn(('close',), log)

    def test_no_memory_leaves_the_clipboard_alone(self):
        user32, kernel32, log = self.fakes(alloc_ok=False)
        with mock.patch.object(clipboard, 'user32', user32), mock.patch.object(clipboard, 'kernel32', kernel32):
            with self.assertRaises(OSError):
                clipboard.copy_text('你好')
        self.assertFalse([entry for entry in log if entry[0] in ('open', 'empty')])


class BailianSetupTests(unittest.TestCase):
    """B07, U01: keys and settings that cannot work are named before any request; a key of the
    other region is recognised by the connection test."""

    def test_plan_keys_access_key_ids_and_paraformer_in_singapore_are_named(self):
        with self.assertRaisesRegex(ValueError, 'Coding Plan / Token Plan'):
            dashscope.DashScopeASR(api_key='sk-sp-0123456789abcdef').check()
        with self.assertRaisesRegex(ValueError, 'AccessKey ID'):
            dashscope.DashScopeASR(api_key='LTAI5tAbCdEfGhIjKlMn1234').check()
        with self.assertRaisesRegex(ValueError, 'Paraformer 只能在北京'):
            dashscope.DashScopeASR(api_key='sk-0123', model='paraformer-realtime-v2', region='intl').check()
        dashscope.DashScopeASR(api_key='sk-0123', model='paraformer-realtime-v2', region='cn').check()
        dashscope.DashScopeASR(api_key='sk-0123', region='intl').check()

    def test_a_key_of_the_other_region_is_named_by_the_test(self):
        tried = []

        def fake_probe(client, timeout, codes=None):
            tried.append((client.region, client.model_name()))
            if client.region == 'intl':
                return True, '阿里云百炼连接正常'
            return False, dashscope.error_message('InvalidApiKey', 'Invalid API-key provided.')
        with mock.patch.object(dashscope, 'probe', fake_probe):
            ok, message = dashscope.DashScopeASR(api_key='sk-1', model='paraformer-realtime-v2').probe()
        self.assertFalse(ok)
        self.assertIn('属于新加坡地域', message)
        self.assertEqual(tried, [('cn', 'paraformer-realtime-v2'), ('intl', 'fun-asr-realtime')])

    def test_a_key_refused_in_both_regions_keeps_the_first_answer(self):
        def fake_probe(client, timeout, codes=None):
            return False, dashscope.error_message('InvalidApiKey', '')
        with mock.patch.object(dashscope, 'probe', fake_probe):
            ok, message = dashscope.DashScopeASR(api_key='sk-1', region='intl').probe()
        self.assertFalse(ok)
        self.assertIn('API Key 无效', message)

    def test_other_failures_are_not_retried_in_another_region(self):
        calls = []

        def fake_probe(client, timeout, codes=None):
            calls.append(client.region)
            return False, dashscope.error_message('Arrearage', '')
        with mock.patch.object(dashscope, 'probe', fake_probe):
            dashscope.DashScopeASR(api_key='sk-1').probe()
        self.assertEqual(calls, ['cn'])

    def test_more_refusals_are_explained(self):
        self.assertIn('限定了可调用的模型', dashscope.error_message('AccessDenied', 'Access denied by API-Key restrictions.'))
        self.assertIn('业务空间', dashscope.error_message('Workspace.AccessDenied', 'Workspace access denied.'))
        self.assertIn('已下线', dashscope.error_message('Endpoint.AccessDenied', ''))
        session = dashscope.DashScopeASR(api_key='sk-1').session(lambda event: None)
        self.assertIn('尚未开通', session.closed_error(1007, 'Model not found'))
        self.assertIn('提前关闭', session.closed_error(1011, 'x'))


class LastWordsTests(unittest.TestCase):
    """Gemini BUG-07: an error the server sent just before closing was reported as a plain
    disconnect, because the next send failed first."""

    def test_an_unread_error_is_preferred_to_the_disconnect(self):
        events = []
        session = dashscope.DashScopeASR(api_key='sk-1').session(events.append)
        frames = iter([json.dumps({'header': {'event': 'task-failed', 'task_id': session.task_id,
                                              'error_code': 'Arrearage', 'error_message': 'arrears'}})])
        session.ws = object()
        session._readable = lambda ws, timeout: True
        session._receive = lambda ws: session.on_text(ws, next(frames))
        self.assertEqual(session._last_words(), '阿里云百炼：阿里云账户已欠费，请充值后重试。错误码 Arrearage')

    def test_nothing_unread_keeps_the_disconnect(self):
        session = dashscope.DashScopeASR(api_key='sk-1').session(lambda event: None)
        session.ws = object()
        session._readable = lambda ws, timeout: False
        self.assertIsNone(session._last_words())


class CloudInsertTests(unittest.TestCase):
    """B08, B09, B10: the built-in engines' typing and endings."""

    def make(self, asr, windows=None, keep_heard=False):
        typed = []
        backend = CloudBackend(asr, None, inserter=typed.append,
                               foreground=(lambda: next(windows)) if windows is not None else None)
        backend.keep_heard = keep_heard
        backend.connect()
        return backend, typed

    def record(self, backend):
        backend.start()
        backend.feed(bytes(3200))
        backend.stop()
        return drain(backend)

    def test_text_is_not_typed_into_another_window(self):
        backend, typed = self.make(FakeASR(final='发给张三'), windows=iter([101, 202]))
        events = self.record(backend)
        self.assertEqual(typed, [])
        self.assertEqual(events[-1]['not_typed'], 'moved')
        self.assertEqual(events[-1]['text'], '发给张三')

    def test_the_same_window_is_typed_into(self):
        backend, typed = self.make(FakeASR(final='你好'), windows=iter([101, 101]))
        self.record(backend)
        self.assertEqual(typed, ['你好'])

    def test_an_unknown_window_does_not_stop_typing(self):
        backend, typed = self.make(FakeASR(final='你好'), windows=iter([0, 202]))
        self.record(backend)
        self.assertEqual(typed, ['你好'])

    def test_a_cancel_revokes_typing_before_the_controller_gets_to_it(self):
        asr = FakeASR(final='别输入', hold=True)
        backend, typed = self.make(asr)
        backend.start()
        backend.feed(bytes(3200))
        backend.stop()
        backend.revoke()          # the UI's cancel, from the RPC thread
        asr.hold.set()            # the final still arrives: the session itself was not cancelled yet
        threading.Event().wait(0.3)
        self.assertEqual(typed, [])
        self.assertIsNone(backend.poll())

    def test_the_controller_revokes_at_once_on_cancel_and_pause(self):
        from core_fakes import make_core
        with tempfile.TemporaryDirectory() as folder:
            core = make_core(Path(folder))
            try:
                revoked = []
                core.controller.backend.revoke = lambda: revoked.append(True)
                core.controller.command('cancel')
                core.controller.command('disarm')
                self.assertEqual(revoked, [True, True])
            finally:
                core.close()

    def test_a_note_broken_off_keeps_what_was_heard(self):
        backend, typed = self.make(FakeASR(partials=('第一句。', '第一句。第二句'), error='连接在任务结束前断开'),
                                   keep_heard=True)
        backend.insert_text = False
        events = self.record(backend)
        # (0.14.12: without a notice of its own - whoever saves it says so)
        self.assertEqual(events[-1]['type'], 'result')
        self.assertEqual(events[-1]['text'], '第一句。第二句')
        self.assertTrue(events[-1]['interrupted'])
        self.assertEqual(typed, [])

    def test_dictation_broken_off_still_types_nothing(self):
        backend, typed = self.make(FakeASR(partials=('一半',), error='连接中断'))
        events = self.record(backend)
        self.assertEqual(events[-1]['kind'], 'error')
        self.assertEqual(typed, [])


class TidepoolPauseTests(unittest.TestCase):
    """B16: a pause the receiver accepted stayed unmarked when the confirming read failed, so
    DotVoice never resumed Tidepool."""

    def test_a_pause_whose_confirmation_failed_is_still_resumed_later(self):
        state = dict(ok=True, fresh=True, control_supported=True, receiver_pid=123, enabled=True,
                     cancel_pending=False, cancel_generation=4, cancel_error=None)
        actions, broken = [], {'on': False}

        def request(method, route, payload=None):
            if method == 'POST':
                actions.append(payload['action'])
                state['enabled'] = payload['action'] == 'resume'
                if payload['action'] == 'pause':
                    state['cancel_generation'] += 1
                    broken['on'] = True   # the connection drops right after the pause went through
                return dict(state)
            if broken['on']:
                broken['on'] = False
                raise RuntimeError('Tidepool 接收器没有响应')
            return dict(state)
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'config.json').write_text(json.dumps({'port': 17876}), encoding='utf-8')
            adapter = TidepoolAdapter(Path(folder), request=request)
            with self.assertRaises(RuntimeError):
                adapter.control('pause', temporary=True)
            self.assertFalse(state['enabled'])
            self.assertTrue(adapter.restore_presenter_pause())
            self.assertTrue(state['enabled'])
            self.assertEqual(actions, ['pause', 'resume'])


class TidepoolMessageTests(unittest.TestCase):
    """Gemini BUG-19d: a receiver that merely did not answer was reported as needing an update."""

    def test_a_refused_connection_is_temporary_and_a_missing_api_needs_the_update(self):
        import urllib.error
        from bridge import tidepool
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'config.json').write_text(json.dumps({'port': 17876}), encoding='utf-8')
            adapter = TidepoolAdapter(root)
            with self.assertRaises(RuntimeError) as missing:
                adapter._request('GET', '/v1/status')   # no control/endpoint.json: the API is not installed
            self.assertEqual(str(missing.exception), tidepool.UPDATE_REQUIRED)
            (root / 'control').mkdir()
            (root / 'control' / 'endpoint.json').write_text(json.dumps(
                {'schema': 1, 'url': 'http://127.0.0.1:9', 'token': 'a' * 40, 'pid': 1}), encoding='utf-8')
            refused = urllib.error.URLError(ConnectionRefusedError(10061, 'refused'))
            with mock.patch('urllib.request.OpenerDirector.open', side_effect=refused):
                with self.assertRaises(RuntimeError) as offline:
                    adapter._request('GET', '/v1/status')
            self.assertEqual(str(offline.exception), tidepool.UNREACHABLE)


class PolishQuoteTests(unittest.TestCase):
    """Gemini BUG-20a: two quotations were taken for quotes around the whole answer."""

    def test_only_quotes_around_the_whole_answer_are_removed(self):
        from bridge.engines.llm import clean_output
        self.assertEqual(clean_output('“产品”和“设计”都要改', '产品和设计都要改'), '“产品”和“设计”都要改')
        self.assertEqual(clean_output('"A" and "B"', 'A and B'), '"A" and "B"')
        self.assertEqual(clean_output('“明天开会。”', '明天开会'), '明天开会。')


class DamagedNoteTests(unittest.TestCase):
    """Gemini BUG-29b, 29c: a damaged note showed a parser's English message, and restoring a
    damaged one moved it out of the trash before failing."""

    def test_a_damaged_note_is_named_in_chinese_and_stays_in_the_trash(self):
        with tempfile.TemporaryDirectory() as folder:
            store = NoteStore(folder)
            note = store.add('一条笔记')
            path = Path(folder) / (note['id'] + '.json')
            path.write_text('{"id": ', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '已损坏'):
                store.update(note['id'], '改一下')
            trashed = store.add('另一条')
            store.delete(trashed['id'])
            in_trash = Path(folder) / '.trash' / (trashed['id'] + '.json')
            in_trash.write_text('not json', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '已损坏'):
                store.restore(trashed['id'])
            self.assertTrue(in_trash.exists())
            self.assertFalse((Path(folder) / (trashed['id'] + '.json')).exists())


class BailianDetailTests(unittest.TestCase):
    """Gemini BUG-14a: a refused parameter lost the server's own explanation."""

    def test_an_invalid_parameter_keeps_the_servers_words(self):
        message = dashscope.error_message('InvalidParameter', 'language_hints value ko is not supported')
        self.assertIn('请求参数无效', message)
        self.assertIn('language_hints value ko is not supported', message)
        self.assertNotIn('Invalid API-key', dashscope.error_message('InvalidApiKey', 'Invalid API-key provided.'))


if __name__ == '__main__':
    unittest.main()
