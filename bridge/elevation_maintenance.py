"""Pause voice sessions while the protected administrator copy is maintained."""
import threading


class _MaintenanceError(RuntimeError):
    pass


def install_maintenance(methods, core):
    control = core.controller
    lock = threading.RLock()
    internal = threading.local()
    held = ready = restore_armed = False
    held_token = None
    intent = restore_intent = 0
    intent_armed = None
    original_command, original_reserve, original_action = control.command, control._reserve, core._action
    blocked = ('arm', 'start', 'latch_start', 'start_note', 'latch_note', 'toggle')
    message = '正在维护管理员副本，语音输入已暂停。'

    def command(action, completion=None, receiver=None, model=None, epoch=None, busy=None):
        nonlocal intent, intent_armed
        with lock:
            if held and action in blocked:
                if model is not None:
                    control._refused('paused', control._pen(model, receiver, epoch))
                    if action in ('latch_start', 'latch_note'):
                        control.latch_unused(receiver)
                    return
                raise _MaintenanceError(message)
            if action in ('arm', 'disarm') and not getattr(internal, 'pausing', False):
                intent += 1
                intent_armed = action == 'arm'
            return original_command(action, completion, receiver, model, epoch, busy)

    def reserve(pen, latch, key=None):
        # A queued Baseus start may already have passed its abort check before the pause.
        with lock:
            if held:
                control._refused('paused', pen, key, latch)
                if latch:
                    control.latch_unused(pen.receiver if pen is not None else None)
                return None
            return original_reserve(pen, latch, key)

    def action(action, epoch=None):
        # Core._action's own signature: the automatic arms (restoring the voice at start, after
        # an engine swap) pass their epoch, and 0.14.0 lost both to a TypeError here.
        nonlocal intent, intent_armed
        with lock:
            if held and action in blocked:
                return {'error': message}
            if action in ('arm', 'disarm'):
                # An action may wait before reaching the controller's own admission gate.
                intent += 1
                intent_armed = action == 'arm'
        try:
            return original_action(action, epoch=epoch)
        except _MaintenanceError as error:
            return {'error': str(error)}

    def status():
        return {'maintenance': held, 'phase': control.phase, 'armed': bool(control.want_armed)}

    def release(token):
        nonlocal held, ready, restore_armed, held_token
        with lock:
            if not held or token != held_token:
                return status()
            held = ready = False
            held_token = None
            rearm = restore_armed and restore_intent == intent and not core.closed.is_set()
            restore_armed = False
            if rearm:
                original_command('arm')
            answer = status()
        core.emit('notice', '管理员副本维护已结束，已恢复语音输入。' if rearm
                  else '管理员副本维护已结束，语音输入保持暂停。')
        return answer

    def maintain(enabled, token):
        nonlocal held, ready, restore_armed, held_token, restore_intent
        if not isinstance(enabled, bool) or not isinstance(token, str) or not token:
            raise ValueError('维护状态无效。')
        with lock:
            if not enabled:
                if held and token == held_token and not ready:
                    raise RuntimeError('正在暂停语音输入，请稍后再试。')
                return release(token)
            if held:
                raise RuntimeError('管理员副本正在维护，请稍后再试。')
            # PV60 reserves on its HID thread under this same lock. A live session is never cut.
            with control.owner_lock:
                if control.phase not in ('idle', 'disconnected', 'error') or control.owner is not None:
                    raise RuntimeError('请等本段语音结束后，再维护管理员副本。')
                restore_armed = bool(control.want_armed) and intent_armed is not False
                restore_intent = intent
                held_token = token
                held = True
                control.want_armed = False
                control.abort.set()
        try:
            # Do not hold the gate lock while waiting: the controller may drain queued starts.
            internal.pausing = True
            control.disarm_and_wait()
        except Exception:
            release(token)
            raise
        finally:
            internal.pausing = False
        with lock:
            ready = True
            answer = status()
        core.emit('notice', message)
        return answer

    control.command, control._reserve, core._action = command, reserve, action
    methods['elevation_maintenance'] = maintain
