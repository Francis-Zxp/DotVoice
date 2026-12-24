"""OpenLess's own settings, read-only: never written, and never its credential vault.

DotVoice needs three things from OpenLess: whether its remote input is on, on which port
(remoteInputEnabled / remoteInputPort), and its dictionary (Doubao hotwords).

- OpenLess 2.0.5 keeps them in one SQLite database, openless.sqlite3 (WAL mode): the preferences
  as the 'preferences.json' row of store_document, the dictionary in dictionary_entry. The old
  JSON files stay behind only as *.migrated.bak.
- Older versions keep preferences.json and dictionary.json.

The database wins when it is there. Up to 0.14.12 DotVoice read only the JSON files, so with
OpenLess 2.0.5 its hotwords were gone and its engine page said remote input was off.
"""
import json
import os
from pathlib import Path
import sqlite3
import threading

DB_NAME = 'openless.sqlite3'
PREFERENCES_ROW = 'preferences.json'


def openless_dir():
    return Path(os.environ.get('APPDATA', str(Path.home()))) / 'OpenLess'


def _stamp(*paths):
    """What changes when a file is written: its time and size (None: not there)."""
    stamp = []
    for path in paths:
        try:
            info = path.stat()
            stamp.append((info.st_mtime_ns, info.st_size))
        except OSError:
            stamp.append(None)
    return tuple(stamp)


class OpenLessStore:
    """`folder`: OpenLess's data folder (%APPDATA%\\OpenLess). `preferences_file` and
    `dictionary_file`: the old JSON files, read when there is no database (default: in `folder`)."""

    def __init__(self, folder=None, preferences_file=None, dictionary_file=None):
        self.folder = Path(folder) if folder else openless_dir()
        self.preferences_file = Path(preferences_file) if preferences_file else self.folder / 'preferences.json'
        self.dictionary_file = Path(dictionary_file) if dictionary_file else self.folder / 'dictionary.json'
        self.lock = threading.Lock()
        self.dictionary_cache = None   # (stamp, entries)

    @property
    def db(self):
        return self.folder / DB_NAME

    @property
    def wal(self):
        return self.folder / (DB_NAME + '-wal')

    def exists(self):
        """OpenLess has kept settings here (installed, whether running or not)."""
        return self.db.exists() or self.preferences_file.exists()

    def preferences(self):
        """OpenLess's preferences (a dict), or None when it has none here. Read afresh each time (a
        reconnect must see a changed port at once). The database busy or damaged: None too, so the
        default port is tried. Raises ValueError when an old preferences.json is there but cannot
        be read (OpenLess may be writing it)."""
        if self.db.exists():
            try:
                with self._open() as rows:
                    row = rows.execute('SELECT payload FROM store_document WHERE name = ?',
                                       (PREFERENCES_ROW,)).fetchone()
                data = json.loads(row[0]) if row else None
            except (sqlite3.Error, ValueError, TypeError, OSError):
                return None
            return data if isinstance(data, dict) else None
        try:
            data = json.loads(self.preferences_file.read_text(encoding='utf-8-sig'))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            raise ValueError('OpenLess preferences unreadable') from None
        return data if isinstance(data, dict) else None

    def dictionary(self):
        """The dictionary entries the way OpenLess's JSON had them ({'phrase', 'enabled', 'hits',
        'createdAt'}, in OpenLess's order), [] when there is none. Read again only when its files
        change; one that cannot be read now (held, half written) keeps the last good entries."""
        with self.lock:
            if self.db.exists():
                stamp = ('db',) + _stamp(self.db, self.wal)
            else:
                stamp = ('json',) + _stamp(self.dictionary_file)
            cached = self.dictionary_cache
            if cached is not None and cached[0] == stamp:
                return cached[1]
            try:
                entries = self._db_dictionary() if stamp[0] == 'db' else self._json_dictionary()
            except (sqlite3.Error, OSError, ValueError, TypeError):
                return cached[1] if cached is not None else []
            self.dictionary_cache = (stamp, entries)
            return entries

    def _json_dictionary(self):
        try:
            data = json.loads(self.dictionary_file.read_text(encoding='utf-8-sig'))
        except FileNotFoundError:
            return []
        return data if isinstance(data, list) else []

    def _db_dictionary(self):
        with self._open() as rows:
            found = rows.execute('SELECT phrase, enabled, hits, created_at FROM dictionary_entry '
                                 'ORDER BY seq').fetchall()
        return [{'phrase': phrase, 'enabled': bool(enabled), 'hits': hits, 'createdAt': created}
                for phrase, enabled, hits, created in found]

    def _open(self):
        """A read-only connection, closed by the with block. OpenLess running: what it has not
        checkpointed yet is in its WAL, read through it beside OpenLess's writer. Not running (no
        WAL): the file is complete and is opened immutable - no lock, and nothing created next to
        it in OpenLess's folder."""
        mode = 'mode=ro' if self.wal.exists() else 'immutable=1'
        return _Closing(sqlite3.connect(f'{self.db.absolute().as_uri()}?{mode}', uri=True, timeout=1))


class _Closing:
    """sqlite3's own context manager only commits; this one closes the connection."""

    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        return self.connection

    def __exit__(self, *exc):
        self.connection.close()
        return False
