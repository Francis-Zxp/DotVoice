"""0.14.14: DotVoice costs the PC less while it idles, and reacts as fast as before (or faster).

Measured on the user's PC with 0.14.13, idle in the tray: 240 wake-ups a second - the endless silent
keep-awake buffer (100), the agent and the interface polling their pipe every 16-20 ms (60 each) - and
200 more in the capture thread whenever a pen was plugged in. Each test pins one of them, and next to
it the reaction time the user feels. (The controller's loop goes on looking five times a second: at
once a second it took OpenLess's late messages and its reconnect too slowly for the next dictation.)

Everything runs on fakes: no microphone, speaker or window is opened."""
import ctypes as c
from pathlib import Path
import socket
import sys
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

from bridge import audio, tidepool  # noqa: E402
from test_bridge import wait_for  # noqa: E402
from test_detail_engines_audio import FakeWinMM  # noqa: E402
import test_wp2_core  # noqa: E402 (the module: its own tests run there, not here again)


class SignallingWinMM(FakeWinMM):
    """The driver with CALLBACK_EVENT: it sets the capture's event when a buffer is full."""

    def waveInOpen(self, handle, index, fmt, callback, instance, flags):
        self.event, self.flags = callback, flags
        return super().waveInOpen(handle)

    def complete(self, payloads):
        super().complete(payloads)
        audio.kernel32.SetEvent(self.event)


class CaptureWakeTests(unittest.TestCase):
    """The capture thread looked every 5 ms for a full 50 ms buffer."""

    def start(self):
        got, driver = [], SignallingWinMM()
        for patch in (mock.patch.object(audio, 'win', driver),
                      mock.patch.object(audio, 'find_device', return_value=(0, 'Baseus')),
                      mock.patch.object(audio, 'interface_path', return_value=None)):
            patch.start()
            self.addCleanup(patch.stop)
        capture = audio.AudioCapture(lambda pcm: got.append(time.perf_counter()), lambda message: None, settle=0)
        waits, real = [], capture.signal.wait
        capture.signal.wait = lambda seconds: (waits.append(seconds), real(seconds))
        capture.start()
        self.addCleanup(capture.close)
        return capture, driver, got, waits

    def test_it_sleeps_until_a_buffer_is_full_and_then_takes_it_at_once(self):
        capture, driver, got, waits = self.start()
        self.assertEqual(driver.flags, audio.CALLBACK_EVENT)
        time.sleep(1)
        self.assertLessEqual(len(waits), 6, 'one look per LOOK, not 200 a second')
        for _ in range(5):
            sent = time.perf_counter()
            driver.complete([b'\x01\x00' * 800])
            wait_for(lambda: got and got[-1] > sent)
            self.assertLess(got[-1] - sent, .02, 'taken when it is full')
            time.sleep(.05)

    def test_a_stop_ends_it_at_once(self):
        capture, *_ = self.start()
        began = time.perf_counter()
        capture.close()
        self.assertLess(time.perf_counter() - began, .1)
        self.assertIsNone(capture.signal.handle, 'its event is given back')
        capture.close()   # again: nothing left to signal

    def test_an_unfinished_close_keeps_the_event_with_the_buffers(self):
        capture, driver, *_ = self.start()
        kept = audio._kept[:]
        self.addCleanup(lambda: audio._kept.__setitem__(slice(None), kept))
        driver.waveInClose = lambda handle: audio.WAVERR_STILLPLAYING
        with mock.patch.object(audio, 'CLOSE_PAUSE', 0):
            capture.close()
        self.assertEqual(len(audio._kept), len(kept) + 1)
        self.assertIs(audio._kept[-1][2], capture.signal)
        self.assertIsNotNone(capture.signal.handle, 'the driver may still set it')


class KeepAwakeWithoutAPenTests(test_wp2_core.KeepAwakeTests):
    """Without a pen no start cue ever plays: the endless silence that keeps the speaker awake for it
    kept the Windows audio engine busy all day."""
    # Only the setup is reused: the keep-awake tests themselves run in test_wp2_core.
    locals().update({name: None for name in dir(test_wp2_core.KeepAwakeTests) if name.startswith('test_')})

    def test_on_mains_without_a_pen_it_stops(self):
        core = self.make_awake(battery=False)
        self.plug(core, model=None)
        core._tick_keep_awake({})
        self.assertEqual(core.keep_awake.calls, ['stop'])

    def test_a_cue_already_playing_on_it_is_not_cut(self):
        core = self.make_awake(battery=False)
        self.plug(core, model=None)
        core.sounds.last_played = time.monotonic()
        core._tick_keep_awake({})
        self.assertEqual(core.keep_awake.calls, [])

    def test_plugging_a_pen_in_starts_it_at_once(self):
        core = self.make_awake(battery=False)
        self.plug(core, model=None)
        core._tick_keep_awake({})
        for model in ('baseus', 'pv60'):
            with self.subTest(model=model):
                core.keep_awake.calls.clear()
                core.keep_awake.wanted, core.keep_awake_idle = False, True
                options = [{**d, 'present': d['id'] == model} for d in core.device_options]
                self.plug(core, model=None)
                with mock.patch('bridge.core.available_profiles', return_value=options):
                    core._devices_changed([])
                wait_for(lambda: core.keep_awake.calls == ['start'], timeout=1)

    def test_with_a_pen_on_mains_it_stays_on_as_before(self):
        core = self.make_awake(battery=False)
        core.pen_active_at = time.monotonic() - 10 * 3600
        core._tick_keep_awake({})
        self.assertEqual(core.keep_awake.calls, [])


class ReceiverOwnerTests(unittest.TestCase):
    """Tidepool installed, its receiver not running: every look (two minutes; twenty seconds with the
    window open) started a PowerShell for two seconds of work."""

    def bound(self, family, address):
        server = socket.socket(family, socket.SOCK_DGRAM)
        self.addCleanup(server.close)
        server.bind((address, 0))
        return server, server.getsockname()[1]

    def test_windows_says_whether_a_port_is_taken(self):
        for family, address in ((socket.AF_INET, '127.0.0.1'), (socket.AF_INET, '0.0.0.0'), (socket.AF_INET6, '::1')):
            with self.subTest(address=address):
                server, port = self.bound(family, address)
                self.assertTrue(tidepool.udp_port_taken(port))
                server.close()
                self.assertFalse(tidepool.udp_port_taken(port))

    def test_a_port_nobody_has_starts_no_powershell(self):
        server, port = self.bound(socket.AF_INET, '127.0.0.1')
        with mock.patch('bridge.tidepool.subprocess.run') as run:
            run.return_value = mock.MagicMock(stdout='[{"pid":1,"exe":"x","command":"y"}]')
            self.assertEqual(tidepool.probe_udp_owner(port), [{'pid': 1, 'exe': 'x', 'command': 'y'}])
            self.assertEqual(run.call_count, 1, 'whose it is, only PowerShell tells')
            server.close()
            self.assertEqual(tidepool.probe_udp_owner(port), [])
            self.assertEqual(run.call_count, 1)
            with mock.patch('bridge.tidepool.udp_port_taken', side_effect=OSError(5, 'no table')):
                tidepool.probe_udp_owner(port)
            self.assertEqual(run.call_count, 2, 'no table: PowerShell answers as before')


if __name__ == '__main__':
    unittest.main()
