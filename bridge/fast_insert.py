"""Shared Unicode text input and read-only OpenLess dictionary hotwords."""
import ctypes as c
from ctypes import wintypes as w
import inspect
import time

from .openless_store import OpenLessStore, openless_dir  # noqa: F401 (openless_dir: older imports)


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
    """`folder`: OpenLess's data folder; its database (OpenLess 2.0.5+) or its dictionary.json."""

    def __init__(self, folder=None, store=None):
        self.store = store or OpenLessStore(folder)

    def hotwords(self):
        """The dictionary's enabled phrases, most useful first ([] without OpenLess)."""
        return _hotwords(self.store.dictionary())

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


class Stopped(OSError):
    """type_text's `keep` said no. `typed`: strokes that had gone in by then (0: nothing)."""

    def __init__(self, typed=0):
        super().__init__('输入已停止')
        self.typed = typed


def type_text(text, sender=None, pause=time.sleep, keep=None):
    """Type text into the focused window without touching the clipboard. OSError if
    nothing went in; PartlyTyped if any strokes went in (do not retype it all). `keep()` is asked
    before every batch - SendInput names no window, so another one may have come to the front
    meanwhile: False ends it there (Stopped)."""
    events = key_events(text)
    send = sender or _send_input
    start = 0
    while start < len(events):
        if keep is not None and not keep():
            raise Stopped(start)
        end = min(start + BATCH * 2, len(events))
        if end < len(events) and 0xD800 <= events[end - 1][1] <= 0xDBFF:
            end += 2   # never between the two halves of an emoji
        try:
            send(events[start:end])
        except OSError as error:
            if start:
                raise PartlyTyped(str(error)) from error
            raise
        start = end
        if start < len(events):
            pause(.008)


def takes_keep(typer):
    """Whether this typer can be stopped between batches (type_text's `keep`)."""
    try:
        return 'keep' in inspect.signature(typer).parameters
    except (TypeError, ValueError):
        return False


def type_while(typer, text, keep):
    """typer(text), stopped between batches once keep() says no (a typer that cannot: only before it)."""
    if takes_keep(typer):
        typer(text, keep=keep)
    elif keep():
        typer(text)
    else:
        raise Stopped()


def _send_input(events):
    array = (_INPUT * len(events))()
    for item, (vk, scan, flags) in zip(array, events):
        item.type = INPUT_KEYBOARD
        item.u.ki = _KEYBDINPUT(vk, scan, flags, 0, 0)
    sent = c.windll.user32.SendInput(len(events), array, c.sizeof(_INPUT))
    if sent != len(events):
        error = PartlyTyped if sent else OSError
        raise error('SendInput 被系统拒绝（目标可能是管理员权限窗口）')
