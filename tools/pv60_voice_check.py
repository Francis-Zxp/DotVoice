"""Real Hanvon PV60 voice-path check with DotVoice's own code (needs the pen and the user).

What runs is what ships: bridge.pv60.PV60Session (handshake, keepalive reads, the voice key, the
microphone switch with its resends and audio_heard), bridge.audio.AudioCapture on the receiver's
own endpoint (found through bridge.instances, as the core does) and a toggle arbitration like the
controller's: 1st short press of the voice key starts (MIC_ON at once), the 2nd ends (MIC_OFF after
the same 0.15 s tail). Only level numbers (RMS / peak per 100 ms) are kept - no audio is stored or
sent anywhere. Nothing is installed; DotVoice must not be driving the PV60 at the same time.

Usage: python -I -u tools/pv60_voice_check.py [--wait SECONDS] [--rounds N] [--out FILE]
Writes a JSON report (verdict, events, levels) and the session's HID trace next to it.
"""
import argparse
import audioop
import json
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bridge import pv60  # noqa: E402
from bridge.audio import RATE, AudioCapture  # noqa: E402
from bridge.controller import PV60_HEARD_PEAK, STOP_TAIL  # noqa: E402
from bridge.instances import InstanceRegistry  # noqa: E402
from bridge.pv60_trace import PV60Trace  # noqa: E402
from bridge.rawinput import devices  # noqa: E402

SPEECH_RMS = 300   # a 100 ms block this loud while the microphone is on counts as real sound
OFF_SETTLE = 0.3   # s for the OFF to be written and the last buffers with sound to come in
AFTER_OFF = 1.0    # s after that in which the endpoint should be back to digital silence


def receiver_target():
    """The PV60 receiver's target ({'id', 'parent'}) the way the core finds it (read-only)."""
    with tempfile.TemporaryDirectory() as folder:
        registry = InstanceRegistry(Path(folder) / 'instances.json')
        registry.update_present(devices(all_supported=True))
        rid = registry.first_present('pv60')
        return registry.target(rid) if rid else None


def main():
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    parser = argparse.ArgumentParser()
    parser.add_argument('--wait', type=float, default=900, help='seconds to wait for the first press')
    parser.add_argument('--rounds', type=int, default=2, help='press-speak-press rounds to record')
    parser.add_argument('--out', default=str(ROOT / 'build' / 'pv60-voice-check.json'))
    args = parser.parse_args()
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    began = time.monotonic()
    lock = threading.Lock()
    events, levels, rounds = [], [], []
    state = {'recording': None, 'stopped': True, 'serial': 0, 'off_at': None, 'stop_at': None}
    done = threading.Event()

    def t():
        return round(time.monotonic() - began, 3)

    def note(kind, **data):
        entry = {'t': t(), 'kind': kind, **data}
        with lock:
            events.append(entry)
        print('%8.3f %s %s' % (entry['t'], kind, ' '.join('%s=%s' % item for item in data.items())), flush=True)

    target = receiver_target()
    note('receiver', target=target)
    trace = PV60Trace(out.with_name(out.stem + '-trace.txt'), version='voice-check')
    session = None

    def active(recording):
        return recording == state['recording'] and not state['stopped']

    def switch_off(recording):
        # The controller's cutoff: the tail has run, then the pen microphone goes off.
        if state['recording'] == recording:
            state['off_at'] = time.monotonic()
            session.mic_off(recording, 'cutoff')
            note('off requested', recording=recording)
            if len(rounds) >= args.rounds:
                threading.Timer(OFF_SETTLE + AFTER_OFF + 0.3, done.set).start()

    def on_voice(down, at):
        """PV60 HID thread, as the controller's arbitration: in memory only, never waits."""
        if not down:
            return 'ignore', None
        with lock:
            if state['stopped']:
                state['serial'] += 1
                recording = state['recording'] = state['serial']
                state['stopped'] = False
                rounds.append({'recording': recording, 'pressed': round(at - began, 3), 'heard_after_ms': None,
                               'heard_peak': None, 'stopped': None})
                verdict = ('start', recording)
            else:
                recording = state['recording']
                state['stopped'], state['stop_at'] = True, time.monotonic()
                rounds[-1]['stopped'] = round(at - began, 3)
                threading.Timer(STOP_TAIL, switch_off, (recording,)).start()
                verdict = ('stop', recording)
        note('voice key', verdict=verdict[0], recording=verdict[1])
        return verdict

    pending = []

    def phase_at(now):
        off = state['off_at']
        if not state['stopped']:
            return 'mic on'
        if state['stop_at'] is not None and (off is None or off < state['stop_at']):
            return 'tail'  # stopped; the OFF follows the 0.15 s tail
        if off is not None and now - off < OFF_SETTLE:
            return 'off settling'
        if off is not None and now - off <= OFF_SETTLE + AFTER_OFF:
            return 'after off'
        return 'idle'

    def on_pcm(pcm):
        now = time.monotonic()
        recording = state['recording'] if not state['stopped'] else None
        if recording is not None and rounds and rounds[-1]['heard_after_ms'] is None:
            peak = audioop.max(pcm, 2)
            if peak >= PV60_HEARD_PEAK:
                rounds[-1]['heard_after_ms'] = round((now - began - rounds[-1]['pressed']) * 1000)
                rounds[-1]['heard_peak'] = peak
                session.audio_heard(recording, peak)
                note('heard', recording=recording, after_ms=rounds[-1]['heard_after_ms'], peak=peak)
        pending.append(pcm)
        if sum(map(len, pending)) >= RATE * 2 // 10:  # 100 ms
            block = b''.join(pending)
            pending.clear()
            phase = phase_at(now)
            with lock:
                levels.append({'t': t(), 'phase': phase, 'round': state['serial'],
                               'rms': audioop.rms(block, 2), 'peak': audioop.max(block, 2)})

    capture = None
    try:
        ready = threading.Event()
        session = pv60.PV60Session(on_voice, lambda message: note('session error', message=message), trace=trace,
                                   on_ready=ready.set, epoch=1, active=active)
        session.receiver = target
        session.begin()
        if not ready.wait(8) or session.error:
            raise RuntimeError('handshake failed: %s' % (session.error or 'timeout'))
        note('handshake ok', status=session.status())
        capture = AudioCapture(on_pcm, lambda message: note('audio error', message=message), 'pv60',
                               target=target, settle=0)
        capture.start()
        note('capture open', endpoint=capture.endpoint)
        note('ready', hint='请打开笔的电源，短按语音键，说一句话，再短按语音键；共 %d 轮' % args.rounds)
        deadline = time.monotonic() + args.wait
        while not done.wait(0.2):
            if session.stopped.is_set():
                raise RuntimeError('the PV60 session ended: %s' % session.error)
            if not rounds and time.monotonic() > deadline:
                note('timeout', waited=args.wait)
                break
    except Exception as exc:
        note('error', error='%s: %s' % (type(exc).__name__, exc))
    finally:
        if capture is not None:
            try:
                capture.close()
            except Exception as exc:
                note('capture close failed', error=str(exc))
        if session is not None:
            status = session.status()
            try:
                session.close('voice check done')
            except Exception as exc:
                note('session close failed', error=str(exc))
            note('closed', status=status)
            if session.thread:
                session.thread.join(3)
        trace.flush(force=True)

    verdict = {'rounds': []}
    for item in rounds:
        n = item['recording']
        on = [b for b in levels if b['round'] == n and b['phase'] == 'mic on']
        after = [b for b in levels if b['round'] == n and b['phase'] == 'after off']
        loud = [b for b in on if b['rms'] >= SPEECH_RMS]
        verdict['rounds'].append({
            **item, 'blocks_with_mic_on': len(on), 'loud_blocks': len(loud),
            'max_rms': max((b['rms'] for b in on), default=0),
            'after_off_max_peak': max((b['peak'] for b in after), default=None),
            'sound': bool(loud),
            'silent_again_after_off': bool(after) and max(b['peak'] for b in after) < PV60_HEARD_PEAK})
    idle = [b for b in levels if b['phase'] == 'idle']
    verdict['idle_max_peak'] = max((b['peak'] for b in idle), default=None)
    verdict['passed'] = (len(verdict['rounds']) >= args.rounds
                         and all(r['sound'] and r['heard_after_ms'] is not None and r['silent_again_after_off']
                                 for r in verdict['rounds']))
    trace_text = trace.text()
    lines = trace_text.splitlines()
    verdict['resends_written'] = sum(1 for line in lines if 'ON resend #' in line and 'cancelled' not in line)
    verdict['resends_cancelled'] = sum(1 for line in lines if 'ON resend #' in line and 'cancelled' in line)
    out.write_text(json.dumps({'verdict': verdict, 'events': events, 'levels': levels},
                              ensure_ascii=False, indent=1), encoding='utf-8')
    print(json.dumps(verdict, ensure_ascii=False, indent=1), flush=True)
    return 0 if verdict['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
