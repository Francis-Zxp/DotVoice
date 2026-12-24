"""Several identical receivers at once: which pen is which, and whose microphone.

Every HID collection and the USB audio function of one receiver hang below the
same USB composite device node, e.g. (measured 2026-10-07 on the BS-OH085):

    HID\\VID_ABC8&PID_CA08&MI_03\\8&701A230&0&0000      (vendor keys, battery)
      -> USB\\VID_ABC8&PID_CA08&MI_03\\7&79B523&0&0003
      -> USB\\VID_ABC8&PID_CA08\\6&4C78E7C&0&2           <- the receiver
    USB\\VID_ABC8&PID_CA08&MI_00\\7&79B523&0&0000       (waveIn "BaseusPresent")
      -> USB\\VID_ABC8&PID_CA08\\6&4C78E7C&0&2

The receiver has no USB serial number, so Windows derives that last instance
id from the USB port: one receiver is one identity per port. When the tree
cannot be read, everything falls back to one instance per model (its stand-in),
which is exactly the single-receiver behaviour of earlier versions. A pen just
plugged in may need that for a moment only: once it can be placed, the stand-in
gives it everything it had (_settle).
"""
import hashlib
import json
from pathlib import Path
import re
import threading
import time

from .devices import PROFILES

MODEL_LABELS = {'baseus': 'BS-OH085', 'pv60': 'PV60'}
IDENTITIES = {model: profile['identity'] for model, profile in PROFILES.items()}
MAX_KNOWN = 16          # absent receivers kept for their names; oldest dropped first
LABEL_MAX = 24
RETRY_UNMAPPED = 1.0    # a node that is still starting is looked up again later
READ_RETRY = .25        # another program (antivirus, backup) briefly holding instances.json
BATTERY_REFRESH = 60.0  # s: an unchanged percentage still moves its report time ("x 分钟前上报") this often
_CONTROL = re.compile(r'[\x00-\x1f\x7f]')


def _read(path):
    """The receiver list of an instances file. A file another program holds open (Windows
    sharing violation) is tried once more; a file of the wrong shape raises ValueError."""
    try:
        text = path.read_text(encoding='utf-8')
    except OSError:
        time.sleep(READ_RETRY)
        text = path.read_text(encoding='utf-8')
    saved = json.loads(text)
    items = saved.get('instances', []) if isinstance(saved, dict) else None
    if not isinstance(items, list):
        raise ValueError('instances')
    return items


def _stamp(mtime, form='%Y-%m-%d %H:%M'):
    return time.strftime(form, time.localtime(mtime))


def _records(items):
    """id -> record for the valid receivers of a saved list; anything else is skipped."""
    records = {}
    for item in items:
        try:
            model = item['model']
            record = {'id': str(item['id']), 'model': model, 'seq': int(item['seq']),
                      'label': (item.get('label') or None) if isinstance(item.get('label'), str) else None,
                      'parent': item.get('parent') if isinstance(item.get('parent'), str) else None,
                      'first_seen': float(item.get('first_seen') or 0),
                      'last_seen': float(item.get('last_seen') or 0),
                      'last_used': float(item['last_used']) if item.get('last_used') is not None else None,
                      'battery': None}
            battery = item.get('battery')
            if isinstance(battery, dict) and type(battery.get('percent')) is int:
                record['battery'] = {'percent': battery['percent'],
                                     'reported_at': float(battery.get('reported_at') or 0)}
                if battery.get('estimate') is True:
                    record['battery']['estimate'] = True
            if model in MODEL_LABELS and record['seq'] > 0:
                records[record['id']] = record
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    return records


def model_of(path):
    upper = (path or '').upper()
    for model, identity in IDENTITIES.items():
        if identity in upper:
            return model
    return None


def interface_instance(path):
    r"""'\\?\HID#VID_x&PID_y&MI_03#8&1&0&0000#{guid}' -> 'HID\VID_x&PID_y&MI_03\8&1&0&0000'.
    Also handles waveIn interface paths, which end in '#{guid}\global'."""
    if not isinstance(path, str):
        return None
    text = path.strip()
    for prefix in ('\\\\?\\', '\\\\.\\', '\\??\\'):
        if text.startswith(prefix):
            text = text[len(prefix):]
            break
    parts = text.split('#')
    if len(parts) < 3 or not all(parts[:3]):
        return None
    return '\\'.join(parts[:3]).upper()


class DeviceTree:
    """Read-only cfgmgr32 walk. Opens no device; failures read as 'unknown'."""

    def __init__(self):
        self.api = None
        self.lock = threading.Lock()

    def _load(self):
        if self.api is None:
            import ctypes as c
            from ctypes import wintypes as w
            cfg = c.WinDLL('cfgmgr32')
            cfg.CM_Locate_DevNodeW.argtypes = [c.POINTER(w.DWORD), w.LPCWSTR, w.ULONG]
            cfg.CM_Get_Parent.argtypes = [c.POINTER(w.DWORD), w.DWORD, w.ULONG]
            cfg.CM_Get_Device_IDW.argtypes = [w.DWORD, w.LPWSTR, w.ULONG, w.ULONG]
            self.api = (c, w, cfg)
        return self.api

    def present(self, instance):
        """True while the device node exists (CM_LOCATE_DEVNODE_NORMAL finds present nodes only)."""
        try:
            with self.lock:
                c, w, cfg = self._load()
            node = w.DWORD()
            return cfg.CM_Locate_DevNodeW(c.byref(node), instance, 0) == 0
        except (OSError, AttributeError, ValueError):
            return True  # unknown is not proof of removal; the audio data timeout still applies

    def parent_of(self, instance):
        """Instance id of the parent device node, or None."""
        try:
            with self.lock:
                c, w, cfg = self._load()
            node, parent = w.DWORD(), w.DWORD()
            if cfg.CM_Locate_DevNodeW(c.byref(node), instance, 0):  # present nodes only
                return None
            if cfg.CM_Get_Parent(c.byref(parent), node.value, 0):
                return None
            buffer = c.create_unicode_buffer(400)
            if cfg.CM_Get_Device_IDW(parent.value, buffer, len(buffer), 0):
                return None
            return buffer.value.upper() or None
        except (OSError, AttributeError, ValueError):
            return None


_default_tree = None


def default_tree():
    global _default_tree
    if _default_tree is None:
        _default_tree = DeviceTree()
    return _default_tree


def usb_parent(path, identity=IDENTITIES['baseus'], tree=None):
    """USB composite device instance id above an interface path, or None."""
    node = interface_instance(path)
    if not node:
        return None
    tree = tree or default_tree()
    target = 'USB\\' + identity.upper() + '\\'
    for _ in range(6):
        if node.startswith(target):
            return node
        try:
            node = tree.parent_of(node)
        except Exception:
            return None
        if not node:
            return None
    return None


def node_present(instance, tree=None):
    return bool((tree or default_tree()).present(instance))


def instance_id(model, parent):
    return '%s:%s' % (model, hashlib.sha1(parent.upper().encode('utf-8')).hexdigest()[:8])


def fallback_id(model):
    """One instance per model when the device tree cannot be read."""
    return instance_id(model, 'fallback:' + IDENTITIES[model])


STAND_INS = frozenset(fallback_id(model) for model in MODEL_LABELS)


def told_apart(rid):
    """`rid`, but None for a stand-in: the usage ledger must not take it for one more pen."""
    return None if rid in STAND_INS else rid


def _clean_label(label):
    if not isinstance(label, str):
        raise ValueError('名称必须是文字')
    text = ' '.join(_CONTROL.sub(' ', label).split())
    if len(text) > LABEL_MAX:
        raise ValueError('名称最多 %d 个字' % LABEL_MAX)
    return text


class InstanceRegistry:
    """Known receivers, their names, battery and use. Thread-safe; cheap per event."""

    def __init__(self, path, tree=None, clock=time.time, monotonic=time.monotonic):
        self.path = Path(path)
        self.tree = tree
        self.clock, self.monotonic = clock, monotonic
        self.lock = threading.RLock()
        self.save_lock = threading.Lock()
        self.known = {}       # id -> record (persisted)
        self.present = {}     # id -> set of HID paths seen now
        self.paths = {}       # upper path -> (model, parent or None, retry_at)
        self.active = None
        # Baseus pens whose microphone latch a refused press left on (the LED blinks): the
        # device list shows it until the pen reports its microphone off (memory only).
        self.latched = set()
        self.placed = {}      # a stand-in settled since -> the receiver it was (follow)
        self.warning = ''
        self._load()
        self.notice = self.warning  # about the file itself: stays for the session

    # -- persistence ------------------------------------------------------------
    def _load(self):
        if not self.path.exists():
            return
        recovered = self.path.with_name(self.path.stem + '-recovered.json')
        try:
            items = _read(self.path)
        except (OSError, ValueError) as error:
            # The original is kept as it is (never replaced by a fresh numbering). Names and
            # numbers go to <name>-recovered.json, read back while the original stays unreadable.
            problem = '被其它程序占用，暂时无法读取' if isinstance(error, OSError) else '已损坏，无法读取'
            items, saved = [], None
            if recovered.exists():
                try:
                    saved = _stamp(recovered.stat().st_mtime)
                    items = _read(recovered)
                except (OSError, ValueError):
                    items, saved = [], None
            using = f'正在使用 {saved} 另存的记录' if saved else '本次重新编号'
            self.warning = (f'设备名称记录 {self.path.name} {problem}：{using}；原文件保留，'
                            f'名称与编号保存到 {recovered.name}。')
            self.path = recovered
            self.known = _records(items)
            return
        self.known = _records(items)
        if recovered.exists():
            self._take_recovered(recovered)

    def _take_recovered(self, recovered):
        """The original reads again, but earlier sessions kept names and numbers in the recovered
        file (the original was unreadable then, so they numbered afresh). Merged by receiver: a
        name given then, the newest battery and use; a receiver only seen then gets the next free
        number. The copy is then renamed, never deleted: it cannot come back later."""
        try:
            mtime = recovered.stat().st_mtime
            try:
                records = _records(_read(recovered))
            except ValueError:
                records = None
            else:
                self._merge(records)
                self._write()  # idempotent: if the rename below fails, the next start merges again
            kept = recovered.with_name(f'{recovered.stem}-{_stamp(mtime, "%Y%m%d-%H%M%S")}.json')
            recovered.rename(kept)  # Windows: never over another kept copy
        except OSError:
            return  # still there: looked at again at the next start
        self.warning = ((f'已并入 {_stamp(mtime)} 另存的设备名称记录（当时 {self.path.name} 无法读取）'
                         if records is not None else
                         f'{_stamp(mtime)} 另存的设备名称记录 {recovered.name} 无法读取，未并入')
                        + f'；该副本已改名为 {kept.name} 保留。')

    def _merge(self, records):
        for record in sorted(records.values(), key=lambda r: (r['model'], r['seq'])):
            old = self.known.get(record['id'])
            if old is None:
                seq = 1 + max((r['seq'] for r in self.known.values() if r['model'] == record['model']), default=0)
                self.known[record['id']] = {**record, 'seq': seq}
                continue
            old['label'] = record['label'] or old['label']
            old['parent'] = record['parent'] or old['parent']
            self._absorb(old, record)
        self._prune(set())

    @staticmethod
    def _absorb(old, record):
        """What another record of the same receiver knows newer: its sight, use and battery."""
        old['last_seen'] = max(old['last_seen'], record['last_seen'])
        if record['last_used'] is not None and record['last_used'] > (old['last_used'] or 0):
            old['last_used'] = record['last_used']
        if record['battery'] and (old['battery'] is None
                                  or record['battery']['reported_at'] >= old['battery']['reported_at']):
            old['battery'] = record['battery']

    def _write(self):
        with self.lock:
            data = {'version': 1, 'instances': sorted(self.known.values(), key=lambda r: (r['model'], r['seq']))}
            text = json.dumps(data, ensure_ascii=False, indent=2)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix('.tmp')
        temp.write_text(text, encoding='utf-8')
        temp.replace(self.path)

    def save(self):
        """Never called with self.lock held (lock order: save_lock, then lock)."""
        with self.save_lock:  # HID, session and RPC threads may all save; the newest wins
            try:
                self._write()
            except OSError:
                self.warning = '设备名称未能保存；重启后可能恢复默认名称。'
            else:
                self.warning = self.notice  # a failed save's warning ends with the next one

    # -- identity -------------------------------------------------------------------
    def _map(self, path):
        """(model, parent or None) for an HID path, cached; failures retried later."""
        upper = (path or '').upper()
        cached = self.paths.get(upper)
        now = self.monotonic()
        if cached and (cached[1] is not None or now < cached[2]):
            return cached[0], cached[1]
        model = model_of(upper)
        parent = usb_parent(upper, IDENTITIES[model], self.tree) if model else None
        if len(self.paths) > 256:
            self.paths.clear()
        self.paths[upper] = (model, parent, now + RETRY_UNMAPPED)
        return model, parent

    def _finishing(self, model, path):
        """Lock held: this path's pen records under its model's stand-in. Placed meanwhile or not,
        it stays that to the end: the ⑥ let go must be the one that was pressed."""
        rid = fallback_id(model)
        return rid == self.active and str(path or '').upper() in self.present.get(rid, ())

    def _settle(self, model, placed):
        """Lock held. `placed`: id -> (parent, paths) of receivers the USB tree can place. The model's
        stand-in was one of them all along: that one takes its number, name, battery and use over,
        and no second pen is left in the list. True when there was one to settle."""
        rid = fallback_id(model)
        record = self.known.get(rid)
        if record is None or rid == self.active:
            return False
        listed = self.present.get(rid)
        if listed:
            mine = [i for i, (_, paths) in placed.items() if paths & listed]
            if not mine:
                return False  # another pen; the stand-in's own one still waits
        else:
            # Not plugged in as that any more (or left by a version that kept both): it is the pen
            # never seen before, or the only one there is.
            others = [r['id'] for r in self.known.values() if r['model'] == model and r['id'] != rid]
            mine = [i for i in placed if i not in self.known] or (others if len(others) == 1 else [])
            if not mine and record['label']:
                return False  # one of several, and nobody can say which: the name is kept
        del self.known[rid]
        self.present.pop(rid, None)
        self.placed.pop(rid, None)
        if mine:
            self.placed[rid] = mine[0]
            real = self.known.get(mine[0])
            if real is None:
                self.known[mine[0]] = {**record, 'id': mine[0], 'parent': placed[mine[0]][0]}
            else:
                real['seq'] = min(real['seq'], record['seq'])
                real['label'] = real['label'] or record['label']
                self._absorb(real, record)
            if rid in self.latched:
                self.latched.add(mine[0])
        self.latched.discard(rid)
        return True

    def follow(self, rid):
        """The id this receiver goes by now: a stand-in's own one, once its pen has been placed. What
        is remembered elsewhere under the id a pen had (a latch left on, a low-battery cue) stays its."""
        with self.lock:
            return rid if rid in self.known else self.placed.get(rid, rid)

    def _stand_in(self, model, groups, unmapped):
        """Lock held: a scan's `groups` (id -> (model, parent, paths)) get the model's stand-in while
        its pen cannot be placed: nothing of this model can, or it was listed so before. True when
        the stand-in was settled."""
        rid = fallback_id(model)
        if rid == self.active:  # _finishing: placed after its recording
            for i in [i for i, group in groups.items() if group[0] == model and group[2] & self.present.get(rid, set())]:
                unmapped = unmapped | groups.pop(i)[2]
        placed = {i: groups[i][1:] for _, i in sorted((group[1], i) for i, group in groups.items() if group[0] == model)}
        settled = bool(placed) and self._settle(model, placed)
        if unmapped and (not placed or unmapped & self.present.get(rid, set())):
            groups[rid] = (model, None, unmapped)
        return settled

    def _create(self, rid, model, parent, present):
        """`present` maps every receiver id present now (including `rid`) to its model."""
        now = self.clock()
        same = [r for r in self.known.values() if r['model'] == model]
        others_present = [i for i, m in present.items() if i != rid and m == model]
        if len(same) == 1 and same[0]['id'] not in present and not others_present:
            # The only receiver ever seen came back on another USB port: keep its name.
            old = self.known.pop(same[0]['id'])
            record = {**old, 'id': rid, 'parent': parent, 'last_seen': now}
            if self.active == old['id']:
                self.active = rid
        else:
            seq = 1 + max((r['seq'] for r in same), default=0)
            record = {'id': rid, 'model': model, 'seq': seq, 'label': None, 'parent': parent,
                      'first_seen': now, 'last_seen': now, 'last_used': None, 'battery': None}
        self.known[rid] = record
        self._prune(set(present) | {rid})
        return record

    def _prune(self, keep):
        while len(self.known) > MAX_KNOWN:
            absent = [r for r in self.known.values() if r['id'] not in keep]
            if not absent:
                return
            del self.known[min(absent, key=lambda r: r['last_seen'])['id']]

    def update_present(self, found):
        """`found` is the RawMonitor device list. Returns True when the list changed."""
        groups, unmapped = {}, {}
        for device in found or ():
            path = str(device.get('path', ''))
            model, parent = self._map(path)
            if not model:
                continue
            if parent:
                groups.setdefault(instance_id(model, parent), (model, parent, set()))[2].add(path.upper())
            else:
                unmapped.setdefault(model, set()).add(path.upper())
        with self.lock:
            changed = False
            for model in MODEL_LABELS:
                changed = self._stand_in(model, groups, unmapped.get(model, set())) or changed
            ids = set(groups)
            models = {rid: group[0] for rid, group in groups.items()}
            # Receivers found in one scan are numbered by their USB location.
            for rid, (model, parent, _) in sorted(groups.items(), key=lambda item: (item[1][1] or '', item[0])):
                if rid not in self.known:
                    self._create(rid, model, parent, models)
                    changed = True
            if ids != set(self.present):
                changed = True
                now = self.clock()
                for rid in ids ^ set(self.present):
                    if rid in self.known:
                        self.known[rid]['last_seen'] = now
            self.present = {rid: groups[rid][2] for rid in ids}
            if self.latched - ids:
                changed = True
                self.latched &= ids  # an unplugged pen's latch is nothing to point out any more
            if self.active not in self.present:
                changed = changed or self.active is not None
                self.active = None
        if changed:
            self.save()
        return changed

    def observe(self, path):
        """Receiver id for an input event (None when it cannot be told apart).
        Returns (id, changed); an event proves its receiver is present."""
        model, parent = self._map(path)
        if not model:
            return None, False
        with self.lock:
            settled = False
            if parent and not self._finishing(model, path):
                rid = instance_id(model, parent)
                settled = self._settle(model, {rid: (parent, {str(path).upper()})})
            else:
                if any(self.known.get(i, {}).get('model') == model for i in self.present):
                    return self._listed(model, path), False
                rid = fallback_id(model)
            if rid in self.present and not settled:
                return rid, False
            if rid not in self.known:
                models = {i: self.known[i]['model'] for i in self.present if i in self.known}
                self._create(rid, model, parent, {**models, rid: model})
            self.present.setdefault(rid, set()).add(str(path).upper())
            self.known[rid]['last_seen'] = self.clock()
        self.save()
        return rid, True

    def resolve(self, path):
        model, parent = self._map(path)
        if not model:
            return None
        with self.lock:
            return instance_id(model, parent) if parent and not self._finishing(model, path) else self._listed(model, path)

    def _listed(self, model, path):
        """Lock held: the present receiver of this model that this path was listed with. The USB
        tree cannot place the path (its node still starts, or the tree cannot be read at all): one
        never listed may be another receiver just plugged in, and its keys must not act as this
        pen's."""
        path = str(path or '').upper()
        return next((i for i, paths in self.present.items()
                     if path in paths and self.known.get(i, {}).get('model') == model), None)

    def target(self, rid):
        """What the audio side needs to open this receiver's own microphone."""
        with self.lock:
            record = self.known.get(rid)
            return {'id': rid, 'parent': record['parent']} if record else None

    def target_for(self, path):
        rid = self.resolve(path)
        return self.target(rid) if rid else None

    def default_target(self, model):
        """The receiver to keep the microphone open on: last used, else first named."""
        with self.lock:
            here = [self.known[i] for i in self.present if i in self.known and self.known[i]['model'] == model]
            if not here:
                return None
            best = min(here, key=lambda r: (-(r['last_used'] or 0), r['seq']))
            return {'id': best['id'], 'parent': best['parent']}

    def primary(self, model):
        """The present receiver whose battery feeds the usage ledger (lowest number)."""
        with self.lock:
            here = [self.known[i] for i in self.present if i in self.known and self.known[i]['model'] == model]
            return min(here, key=lambda r: r['seq'])['id'] if here else None

    def knows(self, model):
        """A receiver of this model is, or was, plugged in here."""
        with self.lock:
            return any(record['model'] == model for record in self.known.values())

    def present_count(self, model):
        with self.lock:
            return sum(1 for i in self.present if self.known.get(i, {}).get('model') == model)

    def first_present(self, model):
        return self.primary(model)

    def is_present(self, rid):
        with self.lock:
            return rid in self.present

    # -- state ------------------------------------------------------------------------
    def battery(self, rid, percent, at=None, estimate=False):
        """`at`: when the pen reported it (default now); `estimate`: worked out from a voltage
        (the PV60), not a percentage the pen sent. True when the pages should show it: a new
        percentage, or the same one reported BATTERY_REFRESH after the time they show."""
        if rid is None or type(percent) is not int or not 0 <= percent <= 100:
            return False
        reported = self.clock() if at is None else float(at)
        with self.lock:
            record = self.known.get(rid)
            if record is None:
                return False
            previous = record['battery']
            changed = (previous is None or previous['percent'] != percent
                       or bool(previous.get('estimate')) != bool(estimate)
                       or reported - previous['reported_at'] >= BATTERY_REFRESH)
            if changed:
                record['battery'] = {'percent': percent, 'reported_at': reported}
                if estimate:
                    record['battery']['estimate'] = True
        if changed:
            self.save()
        return changed

    def set_active(self, rid, used=False):
        """The pen recording now (None when nobody is). `used` stamps last_used."""
        with self.lock:
            if rid is not None and rid not in self.known:
                rid = None
            changed = rid != self.active
            self.active = rid
            if used and rid is not None:
                self.known[rid]['last_used'] = self.clock()
                changed = True
        if changed and used:
            self.save()
        return changed

    def rename(self, rid, label):
        text = _clean_label(label)
        with self.lock:
            if rid not in self.known:
                raise KeyError(rid)
            self.known[rid]['label'] = text or None  # empty restores the default name
        self.save()

    def label(self, rid):
        with self.lock:
            record = self.known.get(rid)
            return self._label(record) if record else None

    def _label(self, record):
        """The name the user gave a pen, else its model: 'PV60', 'BS-OH085 #2' once another of
        that model is known (plugged in or not), so that two pens can be told apart."""
        if record['label']:
            return record['label']
        model = MODEL_LABELS.get(record['model'], record['model'])
        if sum(1 for other in self.known.values() if other['model'] == record['model']) > 1:
            return '%s #%d' % (model, record['seq'])
        return model

    def pen_label(self, model, rid=None):
        """How a message names a pen: the name the user gave it; else, with one pen of its model
        plugged in (or the receiver unknown), 'BS-OH085' / 'PV60'; else 'BS-OH085 #2'."""
        with self.lock:
            record = self.known.get(rid) if rid is not None else None
            if record is None and model is not None:
                here = [self.known[i] for i in self.present if self.known.get(i, {}).get('model') == model]
                record = here[0] if len(here) == 1 else None
            if record is not None:
                model = record['model']
                if record['label']:
                    return record['label']
                if sum(1 for i in self.present if self.known.get(i, {}).get('model') == model) > 1:
                    return self._label(record)
            return MODEL_LABELS.get(model, '这支笔')

    def set_latched(self, rid, on):
        """A Baseus pen's microphone latch is (on) or is no longer (off) left on. True: changed."""
        with self.lock:
            if rid is None or (on and rid not in self.known) or (rid in self.latched) == bool(on):
                return False
            if on:
                self.latched.add(rid)
            else:
                self.latched.discard(rid)
            return True

    def snapshot(self):
        with self.lock:
            records = sorted(self.known.values(), key=lambda r: (r['model'] != 'baseus', r['model'], r['seq']))
            return [{'id': r['id'], 'model': r['model'], 'label': self._label(r),
                     'present': r['id'] in self.present,
                     'battery': dict(r['battery']) if r['battery'] else None,
                     'last_used': r['last_used'], 'active': r['id'] == self.active,
                     'latched': r['id'] in self.latched}
                    for r in records]
