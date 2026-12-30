"""Backend boundary. OpenLess performs insertion - except into an administrator window it
cannot reach, where it inserts nothing and an elevated bridge types the result, or else the
result is kept as not typed (elevated_target, which core_main opts into); the bridge never
types twice."""
from abc import ABC, abstractmethod
import json
import os
from pathlib import Path
import re
import ssl
import struct
import sys
import time
import traceback
from urllib.parse import urlparse
import uuid
import websocket

from .openless_store import OpenLessStore

# OpenLess quit, crashed or restarted (e.g. for an update) without closing the socket cleanly.
POLL_WAIT = .02  # s: how long a look for an answer may hold up the controller
SEND_WAIT = 5    # s: OpenLess may stop reading for a moment (a busy PC) before the recording is given up
LOST = 'OpenLess 连接中断（可能已退出或重启）；不会重放本段音频'
UNKNOWN_REPLY = 'OpenLess 返回了无法识别的数据，此版本可能需要更新协议适配'
# OpenLess ended the recording itself: status done without a count. Its Esc-cancel works in any
# window while it records, so the words say how - the user may only have closed a popup.
CANCELLED = 'OpenLess 已取消本段（它录音时，在任意窗口按 Esc 或在它的胶囊上取消都会这样）'
OPENLESS_EXE = 'openless.exe'


class BackendBusy(RuntimeError):
    """The recognizer is serving another session; retrying later is safe. `reason`: the
    engine's own words (OpenLess's busy reason, English), for diagnosis; None when it gave none."""

    def __init__(self, *args, reason=None):
        super().__init__(*args)
        self.reason = reason


class VoiceBackend(ABC):
    @abstractmethod
    def connect(self): ...
    @abstractmethod
    def start(self): ...
    @abstractmethod
    def feed(self, pcm): ...
    @abstractmethod
    def stop(self): ...
    @abstractmethod
    def poll(self): ...
    @abstractmethod
    def cancel(self): ...
    @abstractmethod
    def close(self): ...

    def session_error(self, event):
        """For a {"kind": "error"} event poll() returned: True when it failed only the current
        recording and the engine is still usable for the next press (the controller then keeps
        the pens armed); False for a connection-level or unclassifiable error (the controller
        reconnects). An engine that cannot tell says False."""
        return False


def elevated_target(own=None, foreground=None, elevated=None, openless_pids=None):
    """Asked before an OpenLess input session: can OpenLess reach the window in front?

    Not when that window's process is elevated and OpenLess is not: OpenLess's TSF commit
    (WM_COPYDATA to its IME inside the target) and its SendInput fallback are both dropped by
    UIPI, its paste fallback restores the clipboard afterwards, and the result frame says none
    of it. OpenLess then inserts nothing and the answer is
    - 'type' when DotVoice runs elevated: it types the result into that window itself.
      OpenLess's level unknown (not found, not readable) counts as not elevated here, as
      DotVoice typing is then the safe choice;
    - 'keep' when DotVoice is not elevated either: nobody can type there, so the result says
      not_typed='elevated' and the core copies it, as for the built-in engines. Only when
      OpenLess was found and reads as not elevated.
    None otherwise, also when the target's level is unknown: OpenLess inserts as usual.
    Never raises."""
    try:
        from . import elevation
        hwnd, pid = (foreground or elevation.foreground_window)()
        if not hwnd or not pid:
            return None
        level = elevated or elevation.process_elevated
        if level(pid) is not True:
            return None
        pids = (openless_pids or (lambda: elevation.process_ids(OPENLESS_EXE)))()
        levels = [level(other) for other in pids]
        if any(value is True for value in levels):
            return None
        if (own or elevation.own_status)().get('elevated'):
            return 'type'
        return 'keep' if levels and all(value is False for value in levels) else None
    except Exception:
        return None   # a broken probe never changes how OpenLess inserts


def audio_frame(session_id, sequence, pcm):
    if not pcm or len(pcm) % 2 or len(pcm) > 65536:
        raise ValueError("PCM 必须为非空 S16LE 音频，单帧不超过 64 KiB")
    return b"OL20" + uuid.UUID(session_id).bytes + struct.pack(">Q", sequence) + pcm


class OpenLessBackend(VoiceBackend):
    """target_probe: asked at each input session's start whether OpenLess can reach the window
    in front (elevated_target: None, or 'type' / 'keep' when it cannot). Opt-in, as it reads the
    live foreground window: core_main passes elevated_target; a backend built without one never
    asks and OpenLess always inserts (a test's result then never depends on what has focus).
    typer: how DotVoice types instead (bridge.fast_insert.type_text)."""

    def __init__(self, url="wss://127.0.0.1:8443/ws", pin_file=None, preferences_file=None,
                 target_probe=None, typer=None):
        parsed = urlparse(url)
        if parsed.scheme != "wss" or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("OpenLess 地址必须是本机 wss 连接")
        self.url = url
        # OpenLess's settings: its database beside this file (OpenLess 2.0.5+), else the file itself.
        self.preferences_file = Path(preferences_file or Path(os.environ.get('APPDATA', '')) /
                                     'OpenLess' / 'preferences.json')
        self._store = None
        self.follow_local_port = url == 'wss://127.0.0.1:8443/ws'
        self.pin_file = Path(pin_file or Path(os.environ.get("APPDATA", "")) /
                             "com.openless.app" / "remote-input-pin.txt")
        self.ws = None
        self.session_id = None
        self.sequence = 0
        self.last_ping = 0
        self.insert_text = True
        self.target_probe, self.typer = target_probe, typer
        # This session, when OpenLess inserts nothing: 'type' DotVoice types the result, 'keep'
        # nobody can (the result says not_typed); None: OpenLess inserts as usual.
        self.local_insert = None
        self.reopen = False         # the socket was closed on purpose after a session OpenLess ended
        self.foreground = None      # () -> (hwnd, pid); None: bridge.elevation.foreground_window
        self.local_window = None    # the window this session's result may be typed into ('type')
        self.revoked = False        # cancelled: DotVoice types nothing of this session any more

    @property
    def store(self):
        """OpenLess's settings (bridge.openless_store), following preferences_file."""
        path = Path(self.preferences_file)
        store = self._store
        if store is None or store.preferences_file != path:
            store = self._store = OpenLessStore(path.parent, preferences_file=path)
        return store

    def endpoint(self):
        """Re-read the local app's port on every reconnect; never scan the LAN."""
        if not self.follow_local_port:
            return self.url
        try:
            prefs = self.store.preferences()
        except ValueError:
            raise RuntimeError('无法读取 OpenLess 远程输入配置，请在 OpenLess 中检查设置') from None
        if prefs is None:
            return self.url
        if prefs.get('remoteInputEnabled') is False:
            raise RuntimeError('OpenLess 的远程输入已关闭，请在其设置中开启')
        port = prefs.get('remoteInputPort', 8443)
        if type(port) is not int or not 1 <= port <= 65535:
            raise RuntimeError('OpenLess 远程输入端口无效')
        return f'wss://127.0.0.1:{port}/ws'

    def _pin(self):
        try:
            pin = self.pin_file.read_text(encoding="utf-8-sig").strip()
        except OSError:
            raise RuntimeError('未找到 OpenLess 配对信息，请先启动 OpenLess 并开启远程输入') from None
        if not re.fullmatch(r"\d{6}", pin):
            raise RuntimeError("OpenLess 配对信息无效，请检查远程输入设置")
        return pin

    def preflight(self):
        """What connect() would refuse for the settings alone, without opening anything: remote input
        switched off, an unusable port, no pairing. Asked while no pen is plugged in (Controller._arm):
        OpenLess is connected only once there is something to record with."""
        if not self.ws:
            self.endpoint()
            self._pin()

    def connect(self):
        if self.ws:
            return
        endpoint = self.endpoint()
        pin = self._pin()
        # OpenLess uses a per-installation self-signed certificate. This exception
        # is restricted above to loopback; the pairing PIN is never logged.
        try:
            ws = websocket.create_connection(endpoint, timeout=5,
                    sslopt={"cert_reqs": ssl.CERT_NONE, "check_hostname": False},
                    http_no_proxy=["127.0.0.1", "localhost", "::1"])
        except (OSError, websocket.WebSocketException) as exc:
            self._log_failure(exc, endpoint)
            raise RuntimeError('OpenLess 远程输入暂不可达；保持启用时将自动重连') from None
        try:
            # "partials": opt into live transcript frames (design/openless-live-text);
            # OpenLess versions without that support ignore the extra field.
            try:
                ws.send(json.dumps({"type": "hello", "pin": pin, "partials": True}))
                auth = json.loads(ws.recv())
            except (websocket.WebSocketTimeoutException, TimeoutError):
                raise RuntimeError('OpenLess 没有回应配对请求（超时），请确认 OpenLess 已启动') from None
            except (websocket.WebSocketException, OSError):
                raise RuntimeError('OpenLess 远程输入暂不可达；保持启用时将自动重连') from None
            except ValueError:
                auth = None
            if not isinstance(auth, dict) or auth.get('type') != 'auth':
                raise RuntimeError('OpenLess 握手格式已变化，此版本需要更新协议适配')
            if not auth.get("ok"):
                if auth.get("reason") == "locked":
                    # Too many wrong PINs (from any loopback client): OpenLess refuses even the
                    # right one for about a minute. Retrying meanwhile does not extend the lock.
                    raise RuntimeError("OpenLess 因配对码多次错误暂停了配对（约 1 分钟），稍后会自动重试")
                raise RuntimeError("OpenLess 认证失败，请检查远程输入设置")
            ws.settimeout(POLL_WAIT)
            self.ws = ws
            self.reopen = False
            self.last_ping = time.monotonic()
        except Exception:
            try:
                ws.close()
            except Exception:
                pass   # the error above is the one to report
            raise

    def _log_failure(self, exc, endpoint):
        """The technical reason behind 暂不可达, to stderr (the shell keeps it as core.log) - once
        per distinct reason, as the reconnect retries every few seconds. Never the PIN, nor a proxy's
        address (it may carry a password)."""
        reason = f'{type(exc).__name__}: {exc}'
        if self._first(reason):
            # The TLS-related settings this process actually sees (an inherited SSLKEYLOGFILE in a
            # missing folder fails every handshake) and where in the stack it failed.
            env = {name: os.environ[name] for name in ('SSLKEYLOGFILE', 'SSL_CERT_FILE', 'SSL_CERT_DIR',
                   'OPENSSL_CONF', 'WEBSOCKET_CLIENT_CA_BUNDLE') if name in os.environ}
            env.update({name: '(set)' for name in ('HTTPS_PROXY', 'https_proxy', 'ALL_PROXY') if os.environ.get(name)})
            where = ' <- '.join(f'{Path(frame.filename).name}:{frame.lineno} {frame.name}'
                                for frame in reversed(traceback.extract_tb(exc.__traceback__)[-4:]))
            try:   # host and port only: a configured address may carry a login
                url = urlparse(endpoint)
                peer = f'{url.hostname}:{url.port or 443}'
            except ValueError:
                peer = 'the configured address'
            print(f'[openless] connect to {peer} failed: {reason} | at {where} | env {env}',
                  file=sys.stderr, flush=True)

    def _first(self, reason):
        """Whether this reason was not logged yet (two that take turns are still said once each)."""
        logged = self.__dict__.setdefault('_logged', set())
        if reason in logged or len(logged) >= 50:
            return False
        logged.add(reason)
        return True

    def _send(self, kind):
        if not self.ws:
            raise RuntimeError("OpenLess 未连接")
        # A cancel never waits for a peer that has stopped reading: the socket is dropped after it.
        self._write(json.dumps({"type": kind}), wait=.02 if kind == "cancel" else SEND_WAIT)

    def _write(self, data, wait=SEND_WAIT, **options):
        ws = self.ws
        try:
            ws.settimeout(wait)
            try:
                ws.send(data, **options)
            finally:
                ws.settimeout(POLL_WAIT)
        except websocket.WebSocketTimeoutException:
            raise RuntimeError('OpenLess 没有及时接收数据（可能卡住）；不会重放本段音频') from None
        except (websocket.WebSocketException, OSError):
            raise RuntimeError(LOST) from None

    def revoke(self):
        """Any thread, with the user's cancel: a result DotVoice types itself stops here, even
        before the controller's thread gets to cancel()."""
        self.revoked = True

    def start(self):
        self.revoked = False
        for attempt in (1, 2):
            self.connect()
            if self.session_id:
                raise RuntimeError("上一段识别尚未结束")
            # An administrator window OpenLess cannot reach: it inserts nothing this time and
            # DotVoice types the result (or keeps it). Decided now, as OpenLess fixes its
            # insertion target at start and refuses to change set_insert during a stream.
            local = self._target_mode() if self.insert_text else None
            window = self._window() if local == 'type' else None
            # Ordered on the same socket before start. This is per-connection, so
            # it does not alter OpenLess shortcuts, settings, or other clients.
            self._write(json.dumps({"type": "set_insert", "value": bool(self.insert_text) and not local}))
            self._send("start")
            deadline = time.monotonic() + 9
            while time.monotonic() < deadline:
                event = self.poll()
                if self.revoked and (not event or event.get("type") != "started"):
                    self._send("cancel")   # 取消 / 暂停 while OpenLess is still starting
                    self._release()
                    return
                if not event:
                    continue
                if event.get("type") == "started":
                    session_id = str(uuid.UUID(event["sessionId"]))
                    self.session_id, self.sequence, self.local_insert = session_id, 0, local
                    # The window OpenLess would have typed into (it fixes its target at start):
                    # DotVoice types there or nowhere.
                    self.local_window = window
                    return
                if event.get("type") == "busy":
                    reason = event.get("reason") if isinstance(event.get("reason"), str) else None
                    self._log_refusal(reason)
                    if attempt == 1 and reason and ("active stream" in reason or "no longer active" in reason):
                        # Not another client: this connection's own stream outlived its session
                        # (OpenLess cancelled it), or OpenLess dropped the connection. Only a new
                        # socket clears that; the reply to start went with the old one.
                        self._release()
                        break
                    raise BackendBusy("OpenLess 正忙，请等待当前识别完成后重新按键", reason=reason)
                if event.get("kind") == "error":
                    raise RuntimeError(event.get("message") or "OpenLess 开始录音失败")
            else:
                # The server may have accepted start even if its acknowledgement was lost.
                self._send("cancel")
                raise RuntimeError("OpenLess 未确认开始；本段已取消，请重新录音")
        raise AssertionError("unreachable: the second attempt returns or raises")

    def _window(self):
        """The foreground window now (None when unknown)."""
        try:
            if self.foreground is None:
                from .elevation import foreground_window
                return foreground_window()[0] or None
            return self.foreground()[0] or None
        except Exception:
            return None

    def _target_mode(self):
        try:
            mode = self.target_probe() if self.target_probe is not None else None
        except Exception:
            return None   # a broken probe never stops a recording: OpenLess inserts as before
        return 'type' if mode is True else mode if mode in ('type', 'keep') else None

    def _log_refusal(self, reason):
        """OpenLess's own reason for a refused start, to stderr (core.log) once per distinct reason."""
        if self._first(f'refused: {reason!r}'):
            print(f'[openless] start refused: {reason!r}', file=sys.stderr, flush=True)

    def feed(self, pcm):
        if not self.session_id:
            raise RuntimeError("没有已确认的录音会话")
        self._write(audio_frame(self.session_id, self.sequence, pcm), opcode=websocket.ABNF.OPCODE_BINARY)
        self.sequence += 1

    def stop(self):
        if self.session_id:
            self._send("stop")

    def poll(self):
        if not self.ws:
            if self.reopen:
                # Closed after a recording OpenLess ended by itself: reconnect now, not on the
                # next press. Failing here is a lost connection and reported as such.
                self.reopen = False
                self.connect()
            return None
        try:
            if time.monotonic() - self.last_ping > 20:
                self.last_ping = time.monotonic()   # (a ping that timed out is not retried every poll)
                self.ws.ping()
            value = self.ws.recv()
        except websocket.WebSocketTimeoutException:
            return None
        except (websocket.WebSocketException, OSError):
            raise RuntimeError(LOST) from None
        if value == "" or value is None:
            raise RuntimeError(LOST)
        if not isinstance(value, str):
            return None
        try:
            event = json.loads(value)
        except ValueError:
            event = None
        if not isinstance(event, dict):
            raise RuntimeError(UNKNOWN_REPLY)
        return self._session_event(event)

    def _session_event(self, event):
        """The current session ends with a result, an error or a cancel from OpenLess's side."""
        active = self.session_id is not None
        kind = event.get("kind")
        if event.get("type") in ("result", "partial") and not active:
            return None  # late, of a session cancelled or failed here: never shown or typed
        if event.get("type") == "result":
            local, self.session_id, self.local_insert = self.local_insert, None, None
            return self._local_result(event, local) if active and local else event
        if kind == "error":
            self.session_id, self.local_insert = None, None
            if active and event.get("type") == "status":
                # OpenLess failed this recording only ('Provider', ...); the pens stay armed.
                self._release()
                return {**event, "session_level": True}
            return event
        if (active and event.get("type") == "status" and kind == "done"
                and type(event.get("insertedChars")) is not int):
            # A completion says done with a count, then sends the result. A cancel on OpenLess's
            # side (its global Esc, its capsule) says done without one and sends nothing more:
            # without this the controller waited for a result until its two-minute guard.
            # cancelled: someone's choice, not a recognition failure - the controller ends it like
            # its own cancel (no error cue); kind/session_level still end it where that is unknown.
            self.session_id, self.local_insert = None, None
            self._release()
            return {"kind": "error", "message": CANCELLED, "session_level": True, "cancelled": True}
        return event

    def _release(self):
        """Close the socket after a recording OpenLess ended by itself: its per-connection stream
        can outlive the session (a cancel or failure before 'stop' never releases it) and every
        later start on this socket would be refused as busy; nothing late can arrive either.
        poll() reconnects."""
        ws, self.ws = self.ws, None
        self.reopen = True
        if ws is not None:
            try:
                ws.close(timeout=1)
            except Exception:
                pass   # the socket is dropped either way

    def _local_result(self, event, mode):
        """OpenLess inserted nothing this time (an administrator window): DotVoice types the text
        ('type'), as the built-in engines do, or cannot either ('keep'). Text that did not (fully)
        go in is marked not_typed: the core copies it to the clipboard and says so."""
        text = event.get("text")
        if not isinstance(text, str) or not text.strip():
            return event
        if mode != "type":
            return {**event, "not_typed": "elevated"}
        start = getattr(self, 'local_window', None)

        def keep():   # never typed into another window that has come to the front
            now = self._window()
            return not (self.revoked or (start and now and now != start))
        from .elevation import ElevatedTarget
        from .fast_insert import PartlyTyped, Stopped, type_text, type_while
        try:
            type_while(self.typer or type_text, text, keep)
        except ElevatedTarget:
            not_typed = "elevated"
        except Stopped as stopped:
            if self.revoked:
                return None   # the controller's cancel is on its way
            not_typed = "switched" if stopped.typed else "moved"
        except PartlyTyped:
            not_typed = "partial"
        except Exception:   # plain OSError (lock screen, UAC prompt) or a typer bug
            not_typed = "refused"
        else:
            return event
        return {**event, "not_typed": not_typed}

    def session_error(self, event):
        """True for what poll() marked session_level - OpenLess's status error for this recording
        ('Provider', ...) and a cancel from its side - while the connection is open or being
        reopened. Anything else (another shape, a lost connection) is False."""
        return (isinstance(event, dict) and event.get("kind") == "error" and event.get("session_level") is True
                and (self.ws is not None or self.reopen))

    def cancel(self):
        active = self.session_id is not None
        try:
            if self.ws:
                self._send("cancel")
        finally:
            self.session_id, self.local_insert = None, None
            if active:
                # Its stream may still answer on this socket: a fresh one for the next session (poll
                # reconnects), so a late result of this one never meets the next one's state.
                self._release()

    def close(self):
        self.reopen = False
        if self.ws:
            self.ws.close(timeout=1)
            self.ws = None
        self.session_id, self.local_insert = None, None
