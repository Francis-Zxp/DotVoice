"""Shared Unicode text input and read-only OpenLess dictionary hotwords."""
import ctypes as c
from ctypes import wintypes as w
import json
import os
from pathlib import Path
import threading
import time


def openless_dir():
    return Path(os.environ.get('APPDATA', str(Path.home()))) / 'OpenLess'


class _Cached:
    """A JSON file re-read only when its modification time changes."""
    def __init__(self, path, parse):
        self.path, self.parse = Path(path), parse
        self.stamp, self.value = None, parse(None)
        self.lock = threading.Lock()

    def get(self):
        with self.lock:
            try:
                stamp = self.path.stat().st_mtime_ns
            except OSError:
                self.stamp, self.value = None, self.parse(None)
                return self.value
            if stamp != self.stamp:
                try:
                    data = json.loads(self.path.read_text(encoding='utf-8-sig'))
                except (OSError, ValueError):
                    data = None
                self.stamp, self.value = stamp, self.parse(data)
            return self.value


def _hotwords(data):
    """The enabled phrases, most useful first: most used (OpenLess counts `hits`), then the
    newest (`createdAt`), then file order. A recogniser's hotword list is short."""
    ranked = []
    for index, entry in enumerate(data if isinstance(data, list) else []):
        phrase = entry.get('phrase') if isinstance(entry, dict) and entry.get('enabled', True) else None
        if not isinstance(phrase, str) or not 2 <= len(phrase.strip()) <= 32:
            continue
        hits = entry.get('hits')
        created = entry.get('createdAt')
        ranked.append((hits if type(hits) is int and hits > 0 else 0,
                       created if isinstance(created, str) else '', -index, phrase.strip()))
    ranked.sort(reverse=True)
    words = []
    for *_, phrase in ranked:
        if phrase not in words:
            words.append(phrase)
    return words


class OpenLessSettings:
    def __init__(self, folder=None):
        folder = Path(folder) if folder else openless_dir()
        self._hotwords = _Cached(folder / 'dictionary.json', _hotwords)

    def hotwords(self):
        """The dictionary's enabled phrases, most useful first ([] without OpenLess)."""
        return list(self._hotwords.get())

# -- typing --------------------------------------------------------------------------
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x2
KEYEVENTF_UNICODE = 0x4
BATCH = 120  # characters per SendInput call; a short pause between batches keeps slow apps in step


class _KEYBDINPUT(c.Structure):
    _fields_ = [('wVk', w.WORD), ('wScan', w.WORD), ('dwFlags', w.DWORD), ('time', w.DWORD),
                ('dwExtraInfo', c.c_size_t)]


class _MOUSEINPUT(c.Structure):
    _fields_ = [('dx', w.LONG), ('dy', w.LONG), ('mouseData', w.DWORD), ('dwFlags', w.DWORD),
                ('time', w.DWORD), ('dwExtraInfo', c.c_size_t)]


class _INPUTUNION(c.Union):
    _fields_ = [('ki', _KEYBDINPUT), ('mi', _MOUSEINPUT)]


class _INPUT(c.Structure):
    _fields_ = [('type', w.DWORD), ('u', _INPUTUNION)]


# Typed as a space: other line and field breaks (a relay's reply may carry them).
_AS_SPACE = frozenset('\t\x0b\x0c\x1c\x1d\x1e\x1f\x85\u2028\u2029')


def typeable(text):
    """What key_events types: line breaks and the other breaks above become spaces; every other
    control character (C0, DEL, C1: \\b deletes, \\x1b closes a dialog, \\x03 is Ctrl+C in a
    terminal, \\x16 pastes) and lone surrogates (unencodable) are dropped. Format characters
    (ZWJ, ZWNJ, variation selectors) stay: emoji sequences and some scripts need them."""
    kept = []
    for ch in text.replace('\r\n', '\n').replace('\r', '\n'):
        if ch == '\n' or ch in _AS_SPACE:
            kept.append(' ')
        elif not (ch < ' ' or '\x7f' <= ch <= '\x9f' or '\ud800' <= ch <= '\udfff'):
            kept.append(ch)
    return ''.join(kept)


def key_events(text):
    """UTF-16 text strokes only. Inline line breaks as spaces so dictation cannot submit, and
    no control characters (typeable); the result and saved note still retain the original text."""
    events = []
    for ch in typeable(text):
        data = ch.encode('utf-16-le')
        for i in range(0, len(data), 2):
            unit = int.from_bytes(data[i:i + 2], 'little')
            events += [(0, unit, KEYEVENTF_UNICODE), (0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)]
    return events


class PartlyTyped(OSError):
    """Some strokes went in before Windows refused the rest (UAC, lock screen…)."""


def type_text(text, sender=None, pause=time.sleep):
    """Type text into the focused window without touching the clipboard. OSError if
    nothing went in; PartlyTyped if any strokes went in (do not retype it all)."""
    events = key_events(text)
    send = sender or _send_input
    for start in range(0, len(events), BATCH * 2):
        try:
            send(events[start:start + BATCH * 2])
        except OSError as error:
            if start:
                raise PartlyTyped(str(error)) from error
            raise
        if start + BATCH * 2 < len(events):
            pause(.008)


def _send_input(events):
    array = (_INPUT * len(events))()
    for item, (vk, scan, flags) in zip(array, events):
        item.type = INPUT_KEYBOARD
        item.u.ki = _KEYBDINPUT(vk, scan, flags, 0, 0)
    sent = c.windll.user32.SendInput(len(events), array, c.sizeof(_INPUT))
    if sent != len(events):
        error = PartlyTyped if sent else OSError
        raise error('SendInput 被系统拒绝（目标可能是管理员权限窗口）')
