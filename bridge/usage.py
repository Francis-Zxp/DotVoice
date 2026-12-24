"""Local telemetry and duration counters, never audio or recognized text.

One ledger per pen model (the core's `ledgers`). Its totals count every recording made with a pen
of that model; its running charge cycle belongs to one pen: `pen` below is a receiver's id
(bridge.instances), None when it is not known. With two pens of one model, the other one's
recordings and battery reports never enter that cycle."""
import copy
import functools
import json
import math
import re
import threading
import time
from pathlib import Path

READ_RETRY = .25  # another program (antivirus, backup) briefly holding it
UNREADABLE = (OSError, ValueError, KeyError, TypeError, AssertionError)
# Counters change slowly: while armed or paused the file is rewritten at most this often, plus
# at once when the voice is switched on or off and when a recording ends (session()).
SAVE_EVERY = 600
# Cells rebound a little after rest: battery_view() keeps the lowest reading of this long,
# unless the value rose by CHARGED or more.
REBOUND, CHARGED = 900, 5
CURVE = 48  # readings the page draws
ARMED = ('idle', 'starting', 'recording', 'processing')
LATENCY_KEY = re.compile(r'[a-z][a-z_]{0,31}')
COUNTERS = ('observed', 'armed', 'recording', 'sessions')
SECONDS = ('audio_seconds', 'speech_seconds')  # newer than version 1's first files: may be missing


def _counter(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def _locked(method):
    """The controller, ticker, HID and RPC threads all use a ledger."""
    @functools.wraps(method)
    def call(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)
    return call


def _read(path):
    """A usage file's checked contents. A file another program holds open (Windows
    sharing violation) is tried once more before giving up."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        time.sleep(READ_RETRY)
        text = path.read_text(encoding="utf-8")
    saved = json.loads(text)
    assert saved['version'] == 1 and isinstance(saved['cycles'], list)
    for key in COUNTERS:
        assert _counter(saved['totals'][key])
    # Shapes tick(), battery() and the core's usage view rely on (a hand-edited file).
    assert all(isinstance(cycle, dict) for cycle in saved['cycles'])
    active = saved.get('active')
    assert active is None or (isinstance(active, dict) and all(_counter(active.get(key)) for key in ('started',) + COUNTERS))
    # Missing in old files, so a damaged one counts as missing too: every recording adds to them.
    for target in (saved['totals'], active):
        if target is not None:
            target.update({key: 0 for key in SECONDS if not _counter(target.get(key))})
    battery = saved.get('battery')
    assert battery is None or (isinstance(battery, dict) and type(battery.get('percent')) is int
                               and isinstance(battery.get('reported_at'), (int, float)))
    samples = saved.get('battery_samples', [])
    assert isinstance(samples, list) and all(
        isinstance(s, dict) and type(s.get('percent')) is int and isinstance(s.get('at'), (int, float)) for s in samples)
    sessions = saved.get('recent_sessions', [])
    assert isinstance(sessions, list) and all(isinstance(s, dict) for s in sessions)
    return saved


def _saved_at(path, form='%Y-%m-%d %H:%M'):
    return time.strftime(form, time.localtime(path.stat().st_mtime))


def _number(value):
    return value if isinstance(value, (int, float)) else 0


def _latency(value):
    """A session's latency breakdown (session_metrics 'latency') as kept: numbers (ms, counts) or
    None under plain snake_case names, and the engine's label. Never any text from the session."""
    if not isinstance(value, dict):
        return None
    kept = {}
    for key, item in value.items():
        if not isinstance(key, str) or not LATENCY_KEY.fullmatch(key):
            continue
        if key == 'engine':
            if isinstance(item, str):
                kept[key] = item[:40]
        elif item is None or (isinstance(item, (int, float)) and not isinstance(item, bool)):
            kept[key] = round(item, 1) if isinstance(item, float) else item
    return kept or None


class UsageLedger:
    def __init__(self, path, clock=time.time, monotonic=time.monotonic):
        self.path, self.clock, self.monotonic = Path(path), clock, monotonic
        self.lock = threading.RLock()
        self.pen = None  # the pen recording now (tick)
        self.data = {"version": 1, "active": None, "cycles": [], "reduced_motion": False,
                     "totals": {"observed": 0, "armed": 0, "recording": 0, "sessions": 0}}
        self.warning = ""
        self.failed = False  # the last save failed: the core said so in self.warning
        if self.path.exists():
            recovered = self.path.with_name(self.path.stem + '-recovered.json')
            try:
                self.data.update(_read(self.path))
            except UNREADABLE as error:
                # The original is kept as it is. New records go to <name>-recovered.json, which
                # is read back while the original stays unreadable (usage-pv60.json has its own).
                problem = '被其它程序占用，暂时无法读取' if isinstance(error, OSError) else '已损坏，无法读取'
                saved = None
                if recovered.exists():
                    try:
                        saved = _saved_at(recovered)
                        self.data.update(_read(recovered))
                    except UNREADABLE:
                        saved = None
                using = f'正在使用之前另存的记录（{saved} 保存）' if saved else '本次从头记录'
                self.warning = (f'续航记录 {self.path.name} {problem}：{using}；原文件保留，'
                                f'新记录保存到 {recovered.name}。')
                self.path = recovered
            else:
                if recovered.exists():
                    self._take_recovered(recovered)
        self.notice = '' if self.failed else self.warning  # a pending commit warning ends on success
        self.last_tick = self.monotonic()
        for target in [self.data['totals'], self.data['active']]:
            if target is not None:
                for key in SECONDS:
                    target.setdefault(key, 0)
        self.data.setdefault('recent_sessions', [])
        self.data.setdefault('battery', None)
        self.data.setdefault('battery_samples', [])
        self.last_save = self.last_tick
        self.phase = 'disconnected'
        self.dirty = self.failed  # a recovery commit may still need a retry
        self.pending = False  # a deferred save (tick(defer=True)) is still due

    def _take_recovered(self, recovered):
        """The original reads again, but earlier sessions kept their records in the recovered file
        (the original was unreadable then). Those were counted from zero, never from the
        original, so they are added to it. The copy is renamed first, never deleted: it is never
        added twice, nor does it come back later as "the saved records"."""
        try:
            mtime = recovered.stat().st_mtime
            try:
                saved = _read(recovered)
            except (ValueError, KeyError, TypeError, AssertionError):
                saved = None
            kept = recovered.with_name(f'{recovered.stem}-{time.strftime("%Y%m%d-%H%M%S", time.localtime(mtime))}.json')
            recovered.rename(kept)  # Windows: never over another kept copy
        except OSError:
            return  # still there: looked at again at the next start
        when = time.strftime('%Y-%m-%d %H:%M', time.localtime(mtime))
        if saved is None:
            self.warning = f'{when} 另存的续航记录 {recovered.name} 无法读取，未并入；该副本已改名为 {kept.name} 保留。'
            return
        before = copy.deepcopy(self.data)
        self._merge(saved)
        self.dirty = True
        try:
            self.save()
        except OSError:
            # Do not retire the recovery after a failed commit: the next start must retry it.
            # Roll back the in-memory merge too, so a later normal save cannot count it twice.
            try:
                kept.rename(recovered)
            except OSError:
                self.warning = f'续航记录合并尚未保存；保留在 {kept.name}，本次运行将继续尝试保存。'
            else:
                self.data = before
                self.failed = self.dirty = False
                self.warning = f'{when} 另存的续航记录未并入：写入失败；{recovered.name} 已保留，下次启动重试。'
            return
        self.warning = f'已并入 {when} 另存的续航记录（当时 {self.path.name} 无法读取）；该副本已改名为 {kept.name} 保留。'

    def _merge(self, saved):
        data = self.data
        counts = {key: value for key, value in saved['totals'].items() if isinstance(value, (int, float))}
        for key, value in counts.items():
            data['totals'][key] = data['totals'].get(key, 0) + value
        mine, theirs = data.get('active'), saved.get('active')
        if theirs is None:
            if mine is not None:  # that observation went on meanwhile
                for key, value in counts.items():
                    mine[key] = mine.get(key, 0) + value
        else:
            if mine is not None and mine['started'] > theirs['started']:
                mine, theirs = theirs, mine
            if mine is not None:  # a newer observation replaced it, as full() does
                data['cycles'].append({**mine, 'ended': theirs['started'], 'complete': False})
            data['active'] = theirs
        for key, limit, order in (('cycles', 20, 'started'), ('recent_sessions', 20, 'ended'),
                                  ('battery_samples', 500, 'at')):
            items = data.get(key, []) + saved.get(key, [])
            data[key] = sorted(items, key=lambda item: _number(item.get(order)))[-limit:]
        battery = saved.get('battery')
        if battery and (data.get('battery') is None or battery['reported_at'] >= data['battery']['reported_at']):
            data['battery'] = battery

    def _targets(self, pen=None):
        """What a recording with this pen counts for: the totals and, when it is that pen's (or
        nobody knows), the running charge cycle."""
        active = self.data['active']
        mine = active is not None and (pen is None or active.get('pen') in (None, pen))
        return [self.data['totals'], active] if mine else [self.data['totals']]

    @_locked
    def tick(self, phase=None, defer=False, pen=None):
        """`defer`: a save due because the voice was switched on or off waits for save_pending()
        (the core plays its cue first). `pen`: the one recording, with a phase."""
        now = self.monotonic()
        delta = max(0, now - self.last_tick)
        self.last_tick = now
        # A suspension/long scheduler gap is unobserved, never counted as use.
        if delta <= 3:
            for target in self._targets():
                target['observed'] += delta
                if self.phase in ARMED:
                    target['armed'] += delta
            if self.phase in ('starting', 'recording'):
                for target in self._targets(self.pen):
                    target['recording'] += delta
            self.dirty = True
        # Switching the voice on or off is kept at once; the phases within a recording are not
        # (the recording's end is: session()).
        switched = phase is not None and (phase in ARMED) != (self.phase in ARMED)
        if phase is not None:
            self.phase, self.pen = phase, pen
        if switched and defer:
            self.pending = True
        elif switched or now - self.last_save >= SAVE_EVERY:
            self.save()

    @_locked
    def save_pending(self):
        """The save a deferred tick() left due, if any."""
        if self.pending:
            self.save()

    @_locked
    def completed(self, pen=None):
        for target in self._targets(pen):
            target['sessions'] += 1
        self.dirty = True

    @_locked
    def audio(self, value, pen=None):
        for target in self._targets(pen):
            for key in SECONDS:
                target[key] = target.get(key, 0) + max(0, float(value.get(key, 0)))
        self.dirty = True

    @_locked
    def battery(self, percent, pen=None):
        if type(percent) is not int or not 0 <= percent <= 100:
            return
        now = self.clock()
        previous = self.data['battery']
        if previous is not None and pen is not None and previous.get('pen') not in (None, pen):
            previous = None  # another pen's: no change of this one
        changed = previous is None or previous['percent'] != percent
        tag = {} if pen is None else {'pen': pen}
        self.data['battery'] = {'percent': percent, 'reported_at': now, 'source': 'baseus_hid', **tag}
        if changed:
            self.data['battery_samples'].append({'percent': percent, 'at': now, **tag})
            self.data['battery_samples'] = self.data['battery_samples'][-500:]
        active = self.data['active']
        other = active is not None and pen is not None and active.get('pen') not in (None, pen)
        # A reported 100 starts observation automatically; repeated 100s do not
        # reset it. A rise is recorded, but is not a claimed charging flag.
        if percent == 100 and (active is None or other or active.get('source') != 'baseus_hid' or
                               (previous and previous['percent'] <= 95)):
            self.full(pen)
            self.data['active'].update(source='baseus_hid', start_percent=100, min_percent=100)
            active, other = self.data['active'], False
        if active and not other and active.get('source') == 'baseus_hid':
            if pen is not None:
                active.setdefault('pen', pen)  # begun by a version that did not note the pen
            active['min_percent'] = min(active.get('min_percent', percent), percent)
            active['last_percent'] = percent
            if percent <= 10:
                # This is a defined observation endpoint, not a firmware alarm.
                active.update(ended=now, complete=True, end_percent=percent, endpoint='10_percent')
                self.data['cycles'].append(active)
                self.data['cycles'] = self.data['cycles'][-20:]
                self.data['active'] = None
        self.dirty = True
        if changed:
            self.save()

    @_locked
    def session(self, value, pen=None):
        record = {key: value.get(key) for key in ('audio_seconds', 'speech_seconds', 'ended', 'outcome')}
        if pen is not None:
            record['pen'] = pen
        latency = _latency(value.get('latency'))
        if latency:
            record['latency'] = latency  # where the time went: the voice page and status.json show it
        self.data['recent_sessions'].append(record)
        self.data['recent_sessions'] = self.data['recent_sessions'][-20:]
        self.dirty = True
        self.save()

    @_locked
    def full(self, pen=None):
        self.tick()
        active = self.data['active']
        if active:
            active.update(ended=self.clock(), complete=False)
            self.data['cycles'].append(active)
        self.data['active'] = dict(started=self.clock(), observed=0, armed=0, recording=0, sessions=0)
        if pen is not None:
            self.data['active']['pen'] = pen
        self.data['cycles'] = self.data['cycles'][-20:]
        self.dirty = True
        self.save()

    @_locked
    def low(self):
        self.tick()
        if not self.data['active']:
            raise ValueError('请先在充满电后标记一次，再记录低电量。')
        active = self.data['active']
        active.update(ended=self.clock(), complete=True)
        self.data['cycles'].append(active)
        self.data['cycles'] = self.data['cycles'][-20:]
        self.data['active'] = None
        self.dirty = True
        self.save()

    @_locked
    def motion(self, reduced):
        self.data['reduced_motion'] = bool(reduced)
        self.dirty = True
        self.save()

    @_locked
    def recent_sessions(self):
        return copy.deepcopy(self.data['recent_sessions'])

    @_locked
    def battery_view(self):
        """The last battery report as every page shows it (None before the first), and the curve
        behind it. The figure is the smoothed one; the report itself is `raw`."""
        battery, samples = self.data['battery'], self.data['battery_samples']
        if battery and battery.get('pen'):
            # Another receiver of this model reported too: its readings are not this pen's curve.
            samples = [s for s in samples if s.get('pen') in (None, battery['pen'])]
        curve = [dict(s) for s in samples[-CURVE:]]
        if not battery:
            return None, curve
        raw = battery['percent']
        low = min([s['percent'] for s in samples if 0 <= battery['reported_at'] - s['at'] <= REBOUND] + [raw])
        return {**battery, 'percent': low if raw - low < CHARGED else raw, 'raw': raw}, curve

    @_locked
    def snapshot(self):
        result = copy.deepcopy(self.data)
        result['warning'] = self.warning
        result['now'] = self.clock()
        return result

    @_locked
    def save(self):
        if not self.dirty:
            self.pending = False
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_suffix('.tmp')
            temp.write_text(json.dumps(self.data, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
            temp.replace(self.path)
        except OSError:
            self.failed = True
            raise
        self.last_save = self.monotonic()
        self.dirty = self.pending = False
        if self.failed:
            # Writing works again: the core's "could not be saved" warning is over.
            self.failed, self.warning = False, self.notice
