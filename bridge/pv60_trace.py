"""PV60 HID diagnostics: a small ring buffer flushed to runtime/pv60-trace.txt.

Only vendor-interface report bytes, timings, return values and errors go in - never audio,
transcripts or anything typed. Thread-safe: the HID thread writes, the core's ticker and the
end of a session flush. Writers never wait for the disk: a flush copies the lines under the
lock and writes the file outside it (temp file, then rename).
"""
from collections import deque
from pathlib import Path
import re
import threading
import time

LINES = 2000         # lines kept; the oldest go first
MAX_BYTES = 1 << 20  # file cap; older lines are left out to stay under it
LINE_CHARS = 16384   # one line (a report descriptor is the longest)
FLUSH_EVERY = 5.0    # s between periodic flushes after a new line
# s between periodic flushes while only a rolling line changed (the keepalive summary, a repeated
# report's count): the core is armed for hours, and rewriting the file every few seconds for a
# counter would wear the disk for nothing.
ROLLING_EVERY = 300.0
HEADER = '# PV60 接收器 HID 诊断记录：只有报文、时间、返回值与错误；不含声音、识别文字或键入内容\n'
# bridge.pv60's minute summary of the keepalive ("keepalive since 16:16:19.270: ping ×277 · ret 33 ·
# write ≤15.8 ms · ping interval ≤235 ms · no replies"). While the pen sleeps every minute says the
# same; consecutive such minutes share one line with a time range instead of filling the trace.
IDLE_SUMMARY = re.compile(r'keepalive since (\d\d:\d\d:\d\d\.\d{3}): (.+)')


def stamp(at):
    """'20:13:05.123', local time."""
    return time.strftime('%H:%M:%S', time.localtime(at)) + '.%03d' % (int(at * 1000) % 1000)


def idle_minute(text):
    """The figures of one keepalive minute summary without any reply from the pen (it sleeps),
    or None for any other line (replies, an unknown part: written as it is)."""
    match = IDLE_SUMMARY.fullmatch(text)
    if match is None:
        return None
    parts = match.group(2).split(' · ')
    if parts[-1] != 'no replies':
        return None
    figures = {'since': match.group(1), 'writes': {}, 'rets': set(), 'slowest': 0.0, 'gap': 0.0}
    if parts[0] != 'no writes':
        for item in parts[0].split(', '):
            name, sep, count = item.rpartition(' ×')
            if not sep or not name or not count.isdigit():
                return None
            figures['writes'][name] = figures['writes'].get(name, 0) + int(count)
    for part in parts[1:-1]:
        slowest = re.fullmatch(r'write ≤(\d+(?:\.\d+)?) ms', part)
        gap = re.fullmatch(r'ping interval ≤(\d+(?:\.\d+)?) ms', part)
        if part.startswith('ret '):
            figures['rets'].update(part[4:].split('/'))
        elif slowest:
            figures['slowest'] = float(slowest.group(1))
        elif gap:
            figures['gap'] = float(gap.group(1))
        else:
            return None
    return figures


def _add(total, minute):
    if total is None:
        return {**minute, 'writes': dict(minute['writes']), 'rets': set(minute['rets'])}
    writes = dict(total['writes'])
    for name, count in minute['writes'].items():
        writes[name] = writes.get(name, 0) + count
    return {'since': total['since'], 'writes': writes, 'rets': total['rets'] | minute['rets'],
            'slowest': max(total['slowest'], minute['slowest']), 'gap': max(total['gap'], minute['gap'])}


def idle_line(figures, minutes, until):
    """Several idle minutes as one line: 'keepalive since 16:16:19.270–16:36:19.092 (21 min idle): …'."""
    parts = ['keepalive since %s–%s (%d min idle): %s' % (
        figures['since'], until, minutes,
        ', '.join('%s ×%d' % item for item in figures['writes'].items()) or 'no writes')]
    if figures['rets']:
        parts.append('ret ' + '/'.join(sorted(figures['rets'])))
        parts.append('write ≤%.1f ms' % figures['slowest'])
    if figures['gap']:
        parts.append('ping interval ≤%.0f ms' % figures['gap'])
    parts.append('no replies')
    return ' · '.join(parts)


class PV60Trace:
    def __init__(self, path=None, version='', lines=LINES, max_bytes=MAX_BYTES, every=FLUSH_EVERY,
                 clock=time.monotonic, wall=time.time, rolling_every=ROLLING_EVERY):
        self.path = Path(path) if path else None
        self.version = version
        self.lines = deque(maxlen=lines)
        self.max_bytes, self.every, self.rolling_every = max_bytes, every, rolling_every
        self.clock, self.wall = clock, wall
        self.lock = threading.Lock()
        self.flush_lock = threading.Lock()
        self.dirty = False   # a new line since the last flush
        self.rolled = False  # only a rolling line changed since then
        self.flushed_at = float('-inf')
        self.key = None  # merge key of the last line: a repeated report or a rolling summary
        self.count = 0
        self.first = ''
        # The last line holds idle keepalive minutes: {'key' (the minute's rolling key), 'base'
        # (earlier minutes' figures, None for the first), 'minutes' (how many), 'current' (this
        # minute's), 'at' (this minute's last update), 'until' (when the earlier ones ended)}.
        self.idle = None

    def begin(self):
        """Session header."""
        now = self.wall()
        self.write('=== 会话开始 · DotVoice %s · %s ===' % (
            self.version or '?', time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now))))

    def write(self, text, key=None):
        """One line. With the same `key` as the last line, that line is replaced (a rolling summary).
        Consecutive idle keepalive minutes (each a rolling line of its own) are merged into one."""
        now = stamp(self.wall())
        text = str(text).replace('\r', ' ').replace('\n', ' | ')[:LINE_CHARS]
        line = now + ' ' + text
        idle = idle_minute(text) if key is not None else None
        with self.lock:
            state = self.idle
            last = state is not None and bool(self.lines) and self.key == state['key']
            if idle is not None and last:
                if key != state['key']:  # the next idle minute joins the earlier ones' line
                    state.update(base=_add(state['base'], state['current']), minutes=state['minutes'] + 1,
                                 until=state['at'], key=key)
                state.update(current=idle, at=now)
                if state['base'] is not None:
                    line = now + ' ' + idle_line(_add(state['base'], idle), state['minutes'] + 1, now)
                self.lines[-1] = line
                self.rolled = True
                self.key = key
                return
            if last and key == state['key'] and state['base'] is not None:
                # This minute heard the pen after all: the idle minutes before it keep their line.
                self.lines[-1] = '%s %s' % (state['until'], idle_line(state['base'], state['minutes'], state['until']))
                self.lines.append(line)
            elif key is not None and key == self.key and self.lines:
                self.lines[-1] = line
            else:
                self.lines.append(line)
            if key is None:
                self.dirty = True
            else:
                self.rolled = True  # a rolling line (new or updated) is routine
            self.key = key
            self.idle = None if idle is None else {'key': key, 'base': None, 'minutes': 0, 'current': idle,
                                                   'at': now, 'until': now}

    def rx(self, report, note=''):
        """A non-empty read, in full. Consecutive identical reports share one line with a count."""
        text = 'rx ' + bytes(report).hex(' ') + (' (%s)' % note if note else '')
        now = stamp(self.wall())
        with self.lock:
            key = ('rx', text)
            if key == self.key and self.lines:
                self.count += 1
                self.lines[-1] = '%s %s ×%d (last %s)' % (self.first, text, self.count, now)
                self.rolled = True
            else:
                self.first, self.count = now, 1
                self.lines.append(now + ' ' + text)
                self.dirty = True
            self.key = key

    def text(self):
        with self.lock:
            return '\n'.join(self.lines)

    def flush(self, force=False):
        """Write the kept lines to `path`. Periodic calls write at most every `every` seconds after
        new lines, and every `rolling_every` seconds while only a rolling line changed; the end of a
        session and errors pass force=True. Never raises."""
        if self.path is None:
            return False
        with self.flush_lock:
            with self.lock:
                since = self.clock() - self.flushed_at
                if not (self.dirty or self.rolled) or (not force and since < (
                        self.every if self.dirty else self.rolling_every)):
                    return False
                lines = list(self.lines)
                self.dirty = self.rolled = False
                self.flushed_at = self.clock()
            header = HEADER.encode('utf-8')
            kept, size = [], len(header)
            for line in reversed(lines):  # newest first, until the cap
                data = (line + '\n').encode('utf-8', 'replace')
                if size + len(data) > self.max_bytes:
                    break
                kept.append(data)
                size += len(data)
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                temp = self.path.with_suffix('.tmp')
                temp.write_bytes(header + b''.join(reversed(kept)))
                temp.replace(self.path)
            except OSError:
                with self.lock:
                    self.dirty = True  # tried again at the next flush
                return False
            return True
