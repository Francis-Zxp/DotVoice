"""Local voice notes. Conservative cleanup; keep the exact backend return.

Notes carry free tags instead of a category chosen before recording. A new
note has no tag (the inbox); older notes keep their 0.6 category as a tag.
"""
import json
import math
import os
from pathlib import Path
import re
import threading
import time
import uuid

TRASH_DAYS = 30
LEGACY_TAGS = {'idea': '灵感', 'paper': '论文'}
# An edited text, so that the whole note still fits one message to the window (bridge.rpc): far more
# than half an hour of talk.
TEXT_MAX, TEXT_MAX_BYTES = 200_000, 700 << 10
TOO_LONG = '这条笔记太长了（最多 20 万字），请拆成几条再保存'
# A whole note (text, its source and the rest) longer than this cannot go out in one reply
# (bridge.core lists notes in pages of whole notes; rpc.MAX_OUTPUT is about 960 KB): no edit makes one.
NOTE_MAX = 940 << 10


def note_size(note):
    """The bytes a note takes in a reply to the window (compact JSON, with its separator)."""
    return len(json.dumps(note, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) + 1
DAMAGED = '已损坏，无法读取；原文件已保留'


def clean_note(text):
    # Only standalone hesitation sounds. Never drop qualifiers such as
    # '可能', negation, repetitions, scientific numbers or technical tokens.
    text = re.sub(r'(^|[，,。！？!?；;\n]\s*)[嗯呃额]+(?:[，,、]\s*|(?=[。！？!?；;\n]|$))', r'\1', text.strip())
    text = re.sub(r'^[，,、。\s]+', '', text)
    # Break after a run of end marks plus any closing quotes / brackets ("？！", "。）"). The
    # lookahead never takes a mark or closer itself, so the end of the text cannot split the run.
    text = re.sub(r'([。！？!?]+[”’」』）)\]]*)\s*(?=[^\s。！？!?”’」』）)\]])', r'\1\n', text)
    return '\n'.join(line.strip() for line in text.splitlines() if line.strip())


def _encodable(text):
    """Half of an emoji (a lone surrogate) cannot be written to a file or sent to the window."""
    return text.encode('utf-16-le', 'surrogatepass').decode('utf-16-le', 'replace')


def _title(text):
    return (text.splitlines() or ['新想法'])[0][:48]


def clean_tags(tags):
    if not isinstance(tags, list):
        raise ValueError('标签格式无效')
    result = []
    for tag in tags:
        if not isinstance(tag, str):
            raise ValueError('标签格式无效')
        tag = tag.strip()[:12]
        if tag and tag not in result:
            result.append(tag)
    if len(result) > 8:
        raise ValueError('一条笔记最多 8 个标签')
    return result


def _valid(note, identifier):
    """Whether a file holds a note as the list shows it (a damaged or hand-edited one may not)."""
    return (isinstance(note, dict) and note.get('id') == identifier
            and all(isinstance(note.get(key), str) for key in ('text', 'source', 'title'))
            and isinstance(note.get('created'), (int, float)) and math.isfinite(note['created']))


def _normalize(note):
    tags = note.get('tags')
    if not isinstance(tags, list):
        legacy = LEGACY_TAGS.get(note.get('category'))
        note['tags'] = [legacy] if legacy else []
    else:
        # A hand-edited file: a non-text tag must not break the whole list (set / sort).
        note['tags'] = [tag for tag in tags if isinstance(tag, str)]
    return note


class NoteStore:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.trash = self.directory / '.trash'
        self.lock = threading.RLock()

    def _path(self, identifier, folder=None):
        if not isinstance(identifier, str) or not re.fullmatch(r'[0-9a-f]{32}', identifier):
            raise ValueError('笔记编号无效')
        return (folder or self.directory) / (identifier + '.json')

    def _save(self, note):
        self.directory.mkdir(parents=True, exist_ok=True)
        target = self._path(note['id'])
        temp = target.with_suffix('.tmp')
        temp.write_text(json.dumps(note, ensure_ascii=False, indent=2), encoding='utf-8')
        temp.replace(target)
        return note

    def _load(self, identifier):
        path = self._path(identifier)
        try:
            note = json.loads(path.read_text(encoding='utf-8'))
        except ValueError:   # never a JSON parser's English message on the page
            raise ValueError('这条笔记的文件' + DAMAGED) from None
        if not isinstance(note, dict):
            raise ValueError('这条笔记的文件' + DAMAGED)
        return _normalize(note)

    def add(self, text, tags=None, duration=None, interrupted=False):
        """`interrupted`: the recognition broke off, and this is only what was heard by then."""
        if not isinstance(text, str) or not text.strip():
            return None
        text = _encodable(text)
        polished = clean_note(text) or text.strip()  # never a note with empty text
        note = {'id': uuid.uuid4().hex, 'created': time.time(), 'tags': clean_tags(tags or []),
                'title': _title(polished), 'source': text, 'text': polished,
                'cleanup': '识别引擎返回原样保存；本地去除独立语气词并分段'}
        if isinstance(duration, (int, float)) and duration >= 0:
            note['duration'] = round(float(duration), 1)
        if interrupted:
            note['interrupted'] = True
        with self.lock:
            return self._save(note)

    def list(self):
        with self.lock:
            notes = []
            unreadable = 0
            for path in self.directory.glob('*.json'):
                try:
                    item = json.loads(path.read_text(encoding='utf-8'))
                    if not _valid(item, path.stem) or self._path(item['id']) != path:
                        raise ValueError('Invalid note')
                    item.update({key: _encodable(item[key]) for key in ('text', 'source', 'title')})
                    notes.append(_normalize(item))
                except (OSError, ValueError, KeyError, TypeError):
                    unreadable += 1
            tags = sorted({t for n in notes for t in n['tags']})
            return {'items': sorted(notes, key=lambda n: n['created'], reverse=True), 'tags': tags,
                    'warning': f'{unreadable} 条笔记暂时无法读取，原文件已保留。' if unreadable else ''}

    def update(self, identifier, text):
        if not isinstance(text, str) or not text.strip():
            raise ValueError('整理稿不能为空')
        text = _encodable(text.strip())
        if len(text) > TEXT_MAX or len(json.dumps(text, ensure_ascii=False).encode('utf-8')) > TEXT_MAX_BYTES:
            raise ValueError(TOO_LONG)
        with self.lock:
            note = self._load(identifier)
            note['text'] = text
            note['title'] = _title(note['text'])  # a corrected first line shows in the list too
            note['updated'] = time.time()
            if note_size(note) > NOTE_MAX:
                # Beside a long source the edit would make a note the list cannot show: the file keeps
                # the last version (until 0.14.12 the note vanished from the list on the next reload).
                raise ValueError(TOO_LONG)
            return self._save(note)

    def set_tags(self, identifier, tags):
        tags = clean_tags(tags)
        with self.lock:
            note = self._load(identifier)
            note['tags'] = tags
            return self._save(note)

    def delete(self, identifier):
        """Move to notes/.trash so the deletion can be undone."""
        with self.lock:
            source = self._path(identifier)
            if not source.exists():
                raise ValueError('笔记不存在或已删除')
            self.trash.mkdir(parents=True, exist_ok=True)
            target = self._path(identifier, self.trash)
            source.replace(target)
            os.utime(target)  # Trash age counts from deletion, not creation.
            return {'id': identifier}

    def restore(self, identifier):
        with self.lock:
            source = self._path(identifier, self.trash)
            if not source.exists():
                raise ValueError('回收站中没有这条笔记')
            target = self._path(identifier)
            if target.exists():
                raise ValueError('同名笔记已存在，未覆盖')
            # Checked before moving, by the same rule as the list: a damaged file stays in the trash
            # rather than leave it for a place where it is not shown either.
            try:
                note = json.loads(source.read_text(encoding='utf-8'))
            except ValueError:
                note = None
            if not _valid(note, identifier):
                raise ValueError('回收站里的这条笔记已损坏，无法恢复；文件仍在回收站')
            self.directory.mkdir(parents=True, exist_ok=True)
            source.replace(target)
            return _normalize(note)

    def purge_trash(self, days=TRASH_DAYS, now=None):
        """Remove notes deleted more than `days` ago from this app's own trash."""
        cutoff = (now or time.time()) - days * 86400
        removed = 0
        with self.lock:
            for path in self.trash.glob('*.json'):
                try:
                    if path.stat().st_mtime < cutoff:
                        path.unlink()
                        removed += 1
                except OSError:
                    pass
        return removed
