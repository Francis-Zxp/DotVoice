//! Owns the Python core process: spawn, JSON-lines requests, events, restarts.
//! The core is reached only through its stdio pipes; no port is opened.

use serde_json::{json, Value};
use std::collections::HashMap;
use std::ffi::{OsStr, OsString};
use std::fs::File;
use std::io::{BufRead, BufReader, ErrorKind, Read, Write};
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tauri::{AppHandle, Emitter, Runtime, Wry};
use tokio::sync::oneshot;

const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const MAX_RESTARTS: usize = 3;
/// bridge/rpc.py MAX_LINE: the core drops a longer request line without replying, so the
/// call would only end with '响应超时' after its whole timeout.
pub const MAX_LINE: usize = 1 << 20;
pub const TOO_LARGE: &str = "内容过大（超过 1 MB），未发送";
/// Waits before each automatic retry when no core could be started at all (missing,
/// quarantined by an antivirus, half-updated): a fix the user makes meanwhile is picked up,
/// and each failure is reported again (the first one, during setup, reaches no page).
const RETRY_BACKOFF: [Duration; 5] = [
    Duration::from_secs(2),
    Duration::from_secs(5),
    Duration::from_secs(15),
    Duration::from_secs(30),
    Duration::from_secs(60),
];
/// A tray or hotkey action: an exclusive arm may wait ~20 s for Tidepool (as core_call).
const ACTION_TIMEOUT: Duration = Duration::from_secs(40);

type Reply = oneshot::Sender<Result<Value, String>>;
type EventHook<R> = Box<dyn Fn(&AppHandle<R>, &str, &Value) + Send + Sync>;
type CommandFactory = Box<dyn Fn() -> Result<Command, String> + Send + Sync>;

/// One line from the core: an event, a reply to a request, or noise.
#[derive(Debug, PartialEq)]
pub enum Line {
    Event(String, Value),
    Reply(u64, Result<Value, String>),
    Ignored,
}

pub fn parse_line(line: &str) -> Line {
    serde_json::from_str::<Value>(line).map_or(Line::Ignored, line_of)
}

/// A message of the core's, already decoded (the agent's pipe hands those over).
fn line_of(mut message: Value) -> Line {
    if let Some(event) = message.get("event").and_then(Value::as_str).map(str::to_string) {
        return Line::Event(event, message.get_mut("data").map(Value::take).unwrap_or(Value::Null));
    }
    match message.get("id").and_then(Value::as_u64) {
        Some(id) => Line::Reply(
            id,
            match message.get("error") {
                Some(error) => Err(error.as_str().unwrap_or("核心返回错误").to_string()),
                None => Ok(message.get_mut("result").map(Value::take).unwrap_or(Value::Null)),
            },
        ),
        None => Line::Ignored,
    }
}

/// One request line, refused here when the core would drop it unanswered (see MAX_LINE;
/// rpc.py measures the line without its newline).
fn encode(message: &Value) -> Result<Vec<u8>, String> {
    let mut line = serde_json::to_vec(message).map_err(|e| e.to_string())?;
    if line.len() > MAX_LINE {
        return Err(TOO_LARGE.into());
    }
    line.push(b'\n');
    Ok(line)
}

fn agent_message(message: &Value) -> Result<Value, String> {
    let mut message = message.clone();
    if message["params"].is_null() { message["params"] = json!({}); }
    if !message["params"].is_object() { return Err("管理员核心只接受对象参数".into()); }
    encode(&message)?;
    Ok(message)
}

/// What a tray or hotkey action should tell the user: the refusal the core answered with,
/// or why there was no answer.
fn action_problem(answer: &Result<Value, String>) -> Option<String> {
    match answer {
        Ok(result) => result.get("error").and_then(Value::as_str).filter(|e| !e.is_empty()).map(str::to_string),
        Err(error) => Some(error.clone()),
    }
}

/// Where a user's action came from (see [`CoreClient::request`]).
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Origin {
    Tray,
    Hotkey,
}

/// A refused tray or hotkey action as the capsule names it: (reason, title). The reason is
/// what the capsule counts repeats by (×N), so another action gets a card of its own.
fn refused_action(method: &str, params: &Value) -> (String, &'static str) {
    let what = ["action", "value", "name"].iter().find_map(|key| params[key].as_str()).unwrap_or("");
    let title = match (method, what) {
        ("action", "arm") => "未能启用语音输入",
        ("action", "disarm") => "未能暂停语音输入",
        ("set_mode", "input") => "未能切换到「输入到光标」",
        ("set_mode", "notes") => "未能切换到「留作笔记」",
        ("hotkey", "toggle_mode") => "未能切换模式",
        ("hotkey", "arm_toggle") => "未能启用 / 暂停语音",
        _ => "这次操作没有执行",
    };
    (format!("{method}:{what}"), title)
}

/// prefs overlay.enabled (the capsule), when this prefs object says it.
fn capsule_pref(prefs: &Value) -> Option<bool> {
    prefs["overlay"]["enabled"].as_bool()
}

/// Why the core program did not start, in words the user can act on: a missing or blocked
/// core is usually an antivirus quarantine (PyInstaller programs that type keys and open HID
/// devices are a common false positive) or a half-finished update.
fn spawn_problem(program: &OsStr, error: &std::io::Error) -> String {
    let name = Path::new(program).file_name().unwrap_or(program).to_string_lossy();
    // ERROR_VIRUS_INFECTED / ERROR_VIRUS_DELETED
    if matches!(error.raw_os_error(), Some(225 | 226)) {
        return format!("{name} 被杀毒软件拦截，请在杀毒软件里恢复并信任点声");
    }
    match error.kind() {
        ErrorKind::NotFound => format!("找不到 {name}（可能被杀毒软件隔离，或安装不完整，请重新安装）"),
        ErrorKind::PermissionDenied => format!("{name} 被系统或杀毒软件阻止运行"),
        _ => error.to_string(),
    }
}

static AGENT_CONNECTED: AtomicBool = AtomicBool::new(false);
static AGENT_ERROR: Mutex<Option<String>> = Mutex::new(None);

pub fn agent_status() -> (bool, Option<String>) {
    (AGENT_CONNECTED.load(Ordering::SeqCst), AGENT_ERROR.lock().unwrap().clone())
}

struct Remote {
    writer: Option<File>,
    peer: Arc<crate::agent_pipe::Peer>,
    core_pid: u32,
}

struct Running {
    child: Child,
    stdin: ChildStdin,
}

/// Take what the slot holds only while it is still `pid`'s.
fn take_if_current<T>(slot: &mut Option<T>, pid: u32, id: impl Fn(&T) -> u32) -> Option<T> {
    if slot.as_ref().map(id) == Some(pid) {
        slot.take()
    } else {
        None
    }
}

pub struct CoreClient<R: Runtime = Wry> {
    app: AppHandle<R>,
    command: CommandFactory,
    /// Where core.log (the core's stderr) goes.
    runtime: PathBuf,
    backoff: Vec<Duration>,
    running: Mutex<Option<Running>>,
    remote: Mutex<Option<Remote>>,
    ownership: Mutex<()>,
    prefer_agent: AtomicBool,
    pending: Mutex<HashMap<u64, Reply>>,
    next_id: AtomicU64,
    /// The running core's ready snapshot; cleared when that core exits.
    pub ready: Mutex<Option<Value>>,
    /// Why no core runs ({message, fatal | code, restarting, retry_in}), for a page that
    /// loads after the event that said so; None while a core runs.
    down: Mutex<Option<Value>>,
    /// The running core's own last 'fatal' (it says why, then exits).
    last_fatal: Mutex<Option<String>>,
    /// prefs overlay.enabled as the core last reported it (on until it says otherwise): a
    /// refused tray or hotkey action is told on the capsule, in the main window only while
    /// the capsule is off.
    capsule: AtomicBool,
    /// Bumped by every new start: a pending automatic retry of an older one stands down.
    retry_gen: AtomicU64,
    /// The first start has come out one way or the other (a core runs, or `down` says why not).
    begun: AtomicBool,
    pub quitting: AtomicBool,
    maintenance: AtomicBool,
    exiting: AtomicUsize,
    restarts: Mutex<Vec<Instant>>,
    on_event: EventHook<R>,
}

pub struct MaintenancePause<R: Runtime> {
    core: Arc<CoreClient<R>>,
    resume: bool,
}

impl<R: Runtime> MaintenancePause<R> {
    pub fn retain(mut self) { self.resume = false; }
}

impl<R: Runtime> Drop for MaintenancePause<R> {
    fn drop(&mut self) {
        if self.resume {
            let core = Arc::clone(&self.core);
            std::thread::spawn(move || {
                core.maintenance.store(false, Ordering::SeqCst);
                if !core.quitting.load(Ordering::SeqCst) { let _ = core.start(); }
            });
        }
    }
}

/// Data folder: installed copies keep user data in %LOCALAPPDATA%\DotVoice,
/// portable copies next to the executable, development builds in the repo.
pub fn data_dir() -> PathBuf {
    if std::env::args().any(|a| a == "--smoke") {
        let root = if cfg!(debug_assertions) { project_root() } else { exe_dir() };
        return root.join("runtime").join("smoke");
    }
    if crate::protected::uses_project_core(cfg!(debug_assertions), crate::elevation::token().elevated) {
        return project_root();
    }
    let exe_dir = exe_dir();
    if exe_dir.join("installed.json").exists() {
        if let Some(data) = crate::protected::user_data() { return data; }
    }
    exe_dir
}

fn exe_dir() -> PathBuf {
    std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(Path::to_path_buf))
        .unwrap_or_else(|| PathBuf::from("."))
}

fn project_root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..").join("..")
}

/// A new core.log for the core's stderr. What the last core wrote (a crash it was restarted
/// after) is kept as core.prev.log; an empty log does not replace an earlier diagnosis.
/// The rename works while an old core still holds the file (Rust opens with FILE_SHARE_DELETE).
fn fresh_log(runtime: &Path) -> std::io::Result<File> {
    let log = runtime.join("core.log");
    if std::fs::metadata(&log).is_ok_and(|m| m.len() > 0) {
        let _ = std::fs::rename(&log, runtime.join("core.prev.log"));
    }
    File::create(log)
}

/// DOTVOICE_CORE (another core program, e.g. a test build) is for development builds only,
/// and never for an elevated process. Any program running as the user can set a user
/// environment variable, and the elevated logon task ('DotVoice (管理员)') would then start
/// that program as administrator without a prompt. A release build always runs
/// core\dotvoice-core.exe next to DotVoice.exe.
fn core_override(debug: bool, elevated: bool, value: Option<OsString>) -> Option<OsString> {
    value.filter(|v| debug && !elevated && !v.is_empty())
}

fn core_command(smoke: bool) -> Result<Command, String> {
    let data = data_dir();
    let elevated = crate::elevation::token().elevated;
    let protected_exe = crate::elevation::exe().filter(|exe| elevated && crate::protected::is_protected_exe(exe));
    let copy = if let Some(exe) = protected_exe {
        crate::protected::verify_agent_exe(&exe, &crate::elevation::current_user_sid().ok_or("无法读取当前账户")?)?
    } else {
        crate::protected::launch_status(smoke, || crate::protected::in_use(false), crate::protected::quick_status)
    };
    let custom = if cfg!(debug_assertions) {
        core_override(true, crate::elevation::token().elevated, std::env::var_os("DOTVOICE_CORE"))
    } else {
        None
    };
    let mut command = if let Some(custom) = custom {
        Command::new(custom)
    } else if crate::protected::uses_project_core(cfg!(debug_assertions), elevated) {
        let root = project_root();
        let mut c = Command::new(root.join(".venv").join("Scripts").join("python.exe"));
        c.arg(root.join("core_main.py"));
        c.current_dir(&root);
        c
    } else {
        let core = exe_dir().join("core");
        let mut c = Command::new(core.join("dotvoice-core.exe"));
        c.current_dir(core);
        c
    };
    if elevated {
        crate::protected::sanitize_command(&mut command);
        if crate::elevation::exe().is_some_and(|exe| crate::protected::is_protected_exe(&exe)) && copy["pin_ok"] != true {
            return Err("管理员副本校验失败，未启动点声核心；请从普通安装目录重新加固".into());
        }
    }
    command.arg("--administrator-copy-status").arg(copy.to_string());
    command.arg("--data").arg(&data);
    if smoke {
        command.arg("--smoke");
    }
    Ok(command)
}

fn allowed_url(url:&str) -> bool {
    url.starts_with("https://github.com/") || ["https://www.volcengine.com/docs/6561/1354869","https://console.volcengine.com/","https://help.aliyun.com/zh/model-studio/get-api-key","https://bailian.console.aliyun.com/","https://modelstudio.console.alibabacloud.com/"].contains(&url)
}

fn open_target(target:&str) -> Result<(),String> {
    use windows_sys::Win32::UI::Shell::ShellExecuteW;
    let target=target.encode_utf16().chain(Some(0)).collect::<Vec<_>>();
    let verb="open".encode_utf16().chain(Some(0)).collect::<Vec<_>>();
    let result=unsafe {ShellExecuteW(std::ptr::null_mut(),verb.as_ptr(),target.as_ptr(),std::ptr::null(),std::ptr::null(),1)} as isize;
    if result>32 {Ok(())} else {Err(format!("无法打开（Windows 错误 {result}）"))}
}

impl CoreClient<Wry> {
    pub fn new(
        app: AppHandle,
        smoke: bool,
        on_event: impl Fn(&AppHandle, &str, &Value) + Send + Sync + 'static,
    ) -> Arc<Self> {
        let command: CommandFactory = Box::new(move || core_command(smoke));
        let core = Self::with_command(app, command, data_dir().join("runtime"), RETRY_BACKOFF.to_vec(), on_event);
        core.prefer_agent.store(!smoke && !crate::elevation::token().elevated &&
            (crate::elevation::automatic_elevation_allowed() || std::env::args().any(|a|a == "--attach")), Ordering::SeqCst);
        core
    }
}

impl<R: Runtime> CoreClient<R> {
    fn with_command(
        app: AppHandle<R>,
        command: CommandFactory,
        runtime: PathBuf,
        backoff: Vec<Duration>,
        on_event: impl Fn(&AppHandle<R>, &str, &Value) + Send + Sync + 'static,
    ) -> Arc<Self> {
        Arc::new(Self {
            app,
            command,
            runtime,
            backoff,
            running: Mutex::new(None),
            remote: Mutex::new(None),
            ownership: Mutex::new(()),
            prefer_agent: AtomicBool::new(false),
            pending: Mutex::new(HashMap::new()),
            next_id: AtomicU64::new(1),
            ready: Mutex::new(None),
            down: Mutex::new(None),
            last_fatal: Mutex::new(None),
            capsule: AtomicBool::new(true),
            retry_gen: AtomicU64::new(0),
            begun: AtomicBool::new(false),
            quitting: AtomicBool::new(false),
            maintenance: AtomicBool::new(false),
            exiting: AtomicUsize::new(0),
            restarts: Mutex::new(Vec::new()),
            on_event: Box::new(on_event),
        })
    }

    pub fn spawn(self: &Arc<Self>) -> Result<(), String> {
        let _ownership = self.ownership.lock().unwrap();
        if self.quitting.load(Ordering::SeqCst) { return Err("点声正在退出".into()); }
        if self.maintenance.load(Ordering::SeqCst) { return Err("正在维护管理员组件，语音输入已暂停。".into()); }
        if self.exiting.load(Ordering::SeqCst) != 0 { return Err("旧核心仍在停止，请稍后重试。".into()); }
        {
            let mut remote = self.remote.lock().unwrap();
            if let Some(owner) = remote.as_ref() {
                if !owner.peer.exited() {
                    return if owner.writer.is_some() { Ok(()) } else { Err("管理员核心尚未确认退出".into()) };
                }
                remote.take();
                AGENT_CONNECTED.store(false, Ordering::SeqCst);
                *self.ready.lock().unwrap() = None;
                for (_, reply) in self.pending.lock().unwrap().drain() { let _ = reply.send(Err("管理员核心已退出".into())); }
            }
        }
        if self.running.lock().unwrap().is_none() && self.prefer_agent.load(Ordering::SeqCst) && crate::protected::in_use(false) {
            match self.attach_agent() {
                Ok(()) => return Ok(()),
                Err(error) => {
                    self.prefer_agent.store(false, Ordering::SeqCst);
                    *AGENT_ERROR.lock().unwrap() = Some(error.clone());
                    (self.on_event)(&self.app, "notice", &json!(error));
                    let _ = self.app.emit("core://event", json!({"event":"notice","data":error}));
                    if self.remote.lock().unwrap().is_some() { return Err("管理员核心仍在停止，语音暂时暂停；设置仍可使用。".into()); }
                }
            }
        }
        // One core at a time: the '重新启动核心' button and the auto-restart can meet here.
        let mut running = self.running.lock().unwrap();
        if self.maintenance.load(Ordering::SeqCst) { return Err("正在维护管理员副本，语音输入已暂停。".into()); }
        if let Some(running) = running.as_mut() {
            return match running.child.try_wait() {
                Ok(None) => Ok(()),
                Ok(Some(_)) => Err("旧核心正在完成退出，请稍后重试".into()),
                Err(_) => Err("无法确认旧核心状态，未启动第二个核心".into()),
            };
        }
        // A smoke core opens no microphone or HID and takes no core mutex (core_main), so it
        // runs beside the user's live core - elevated or not - as it always has.
        if !cfg!(test) && !std::env::args().any(|a| a == "--smoke") { crate::agent::core_available()?; }
        let mut command = (self.command)()?;
        if self.quitting.load(Ordering::SeqCst) || self.maintenance.load(Ordering::SeqCst) { return Err("点声核心已暂停启动".into()); }
        let _ = std::fs::create_dir_all(&self.runtime);
        let stderr = fresh_log(&self.runtime).map(Stdio::from).unwrap_or_else(|_| Stdio::null());
        command
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(stderr)
            .creation_flags(CREATE_NO_WINDOW);
        let mut child = command
            .spawn()
            .map_err(|e| format!("无法启动点声核心：{}", spawn_problem(command.get_program(), &e)))?;
        let (Some(stdin), Some(stdout)) = (child.stdin.take(), child.stdout.take()) else {
            let _ = child.kill();
            let _ = child.wait();
            return Err("无法启动点声核心：核心的输入输出管道不可用".into());
        };
        let pid = child.id();
        *self.ready.lock().unwrap() = None;
        *self.down.lock().unwrap() = None;
        *self.last_fatal.lock().unwrap() = None;
        *running = Some(Running { child, stdin });
        drop(running);
        let me = Arc::clone(self);
        let reader = std::thread::Builder::new()
            .name("core-reader".into())
            .spawn(move || me.read_loop(stdout, pid));
        if let Err(error) = reader {
            // Nobody would ever read it, wait on it or restart it.
            if let Some(mut lost) = take_if_current(&mut *self.running.lock().unwrap(), pid, |r| r.child.id()) {
                let _ = lost.child.kill();
                let _ = lost.child.wait();
            }
            return Err(format!("无法启动点声核心：{error}"));
        }
        Ok(())
    }

    /// Start a core; when none can be started, say why ('fatal' to the shell and the pages,
    /// [`Self::status`] for a page that loads later) and try again on the backoff schedule
    /// until one runs or a newer start (the restart button, an auto-restart) takes over.
    pub fn start(self: &Arc<Self>) -> Result<(), String> {
        let generation = self.retry_gen.fetch_add(1, Ordering::SeqCst) + 1;
        self.attempt(generation, 0)
    }

    fn attempt(self: &Arc<Self>, generation: u64, tries: usize) -> Result<(), String> {
        let error = match self.spawn() {
            Ok(()) => { self.begun.store(true, Ordering::SeqCst); return Ok(()); }
            Err(error) => error,
        };
        let wait = self.backoff.get(tries).copied();
        let message = match wait {
            Some(wait) => format!("{error}；{} 秒后自动重试", wait.as_secs().max(1)),
            None => format!("{error}；已停止自动重试，可点「重新启动核心」再试"),
        };
        *self.ready.lock().unwrap() = None;
        *self.down.lock().unwrap() = Some(json!({
            "message": message,
            "fatal": true,
            "retry_in": wait.map(|w| w.as_secs().max(1)),
        }));
        self.begun.store(true, Ordering::SeqCst);
        let data = json!(message);
        (self.on_event)(&self.app, "fatal", &data);
        let _ = self.app.emit("core://event", json!({ "event": "fatal", "data": data }));
        if let Some(wait) = wait {
            let me = Arc::clone(self);
            std::thread::spawn(move || {
                std::thread::sleep(wait);
                let current = me.retry_gen.load(Ordering::SeqCst) == generation;
                if current && !me.quitting.load(Ordering::SeqCst) && !me.is_running() {
                    let _ = me.attempt(generation, tries + 1);
                }
            });
        }
        Err(message)
    }

    /// A stop owns the process lock while waiting for exit. Readers must keep draining
    /// both transports then, otherwise a full output pipe prevents the core from exiting.
    /// Check again while waiting: shutdown can take ownership after a line was read.
    fn message_ownership(&self) -> Option<std::sync::MutexGuard<'_, ()>> {
        loop {
            if self.quitting.load(Ordering::SeqCst) || self.maintenance.load(Ordering::SeqCst) { return None; }
            match self.ownership.try_lock() {
                Ok(owner) => return Some(owner),
                Err(std::sync::TryLockError::WouldBlock) => std::thread::sleep(Duration::from_millis(2)),
                Err(error) => panic!("core ownership poisoned: {error}"),
            }
        }
    }

    fn read_loop(self: Arc<Self>, stdout: impl Read, pid: u32) {
        self.read_stream(stdout, pid, false);
    }

    fn read_stream(self: Arc<Self>, stdout: impl Read, pid: u32, remote: bool) {
        let reader = BufReader::new(stdout);
        let mut reader = reader;
        loop {
            let mut bytes = Vec::new();
            match Read::take(&mut reader, (MAX_LINE + 2) as u64).read_until(b'\n', &mut bytes) {
                Ok(0) | Err(_) => break,
                Ok(_) if bytes.len() > MAX_LINE + 1 => break,
                Ok(_) => {}
            }
            let Ok(line) = String::from_utf8(bytes) else { break };
            let Some(_ownership) = self.message_ownership() else { continue };
            let current = self.running.lock().unwrap().as_ref().is_some_and(|r|r.child.id()==pid);
            if current {
                self.receive(parse_line(&line));
            }
        }
        if remote { self.remote_exited(pid); } else { self.exited(pid); }
    }

    fn receive(&self, line: Line) {
        match line {
                Line::Event(event, data) => {
                    let prefs = match event.as_str() {
                        "ready" => Some(&data["prefs"]),
                        "prefs" => Some(&data),
                        _ => None,
                    };
                    if let Some(on) = prefs.and_then(capsule_pref) {
                        self.capsule.store(on, Ordering::SeqCst);
                    }
                    if event == "ready" {
                        *self.ready.lock().unwrap() = Some(data.clone());
                    } else if event == "fatal" {
                        *self.last_fatal.lock().unwrap() = data.as_str().map(str::to_string);
                    }
                    (self.on_event)(&self.app, &event, &data);
                    let _ = self.app.emit("core://event", json!({ "event": event, "data": data }));
                }
                Line::Reply(id, result) => {
                    if let Some(reply) = self.pending.lock().unwrap().remove(&id) {
                        let _ = reply.send(result);
                    }
                }
                Line::Ignored => {}
            }
    }

    fn exited(self: &Arc<Self>, pid: u32) {
        // Only this reader's own core: one that was replaced (or taken by shutdown) must not
        // take, and wait on, the core now running, nor fail its requests or restart it.
        let mine = {
            let mut running = self.running.lock().unwrap();
            let mine = take_if_current(&mut *running, pid, |r| r.child.id());
            // Keep the child visible to maintenance until wait confirms its exit, even if
            // stdout closes while the process is still alive outside the running slot.
            if mine.is_some() { self.exiting.fetch_add(1, Ordering::SeqCst); }
            mine
        };
        let Some(Running { mut child, stdin }) = mine else { return };
        // Outside the lock, and with its input closed so a core still alive sees EOF and exits.
        drop(stdin);
        let status = child.wait();
        if status.is_ok() { self.exiting.fetch_sub(1, Ordering::SeqCst); }
        let code = status.ok().and_then(|s| s.code());
        let _ownership = self.ownership.lock().unwrap();
        // A restart ('重新启动核心') may have installed the next core while this one was exiting:
        // the snapshot, the waiting requests and core_exit belong to that core now - leave them.
        // (This core's own unanswered requests run out on their timeouts.)
        if self.is_running() {
            return;
        }
        // Its snapshot died with it: a page loaded from now on must not show it as running.
        *self.ready.lock().unwrap() = None;
        for (_, reply) in self.pending.lock().unwrap().drain() {
            let _ = reply.send(Err("点声核心已退出".into()));
        }
        if self.quitting.load(Ordering::SeqCst) {
            return;
        }
        let restart = !self.maintenance.load(Ordering::SeqCst) && {
            let mut times = self.restarts.lock().unwrap();
            times.retain(|t| t.elapsed() < Duration::from_secs(60));
            times.push(Instant::now());
            times.len() <= MAX_RESTARTS
        };
        // The core's own reason when it gave one (it reports 'fatal', then exits).
        let message = self.last_fatal.lock().unwrap().take().unwrap_or_else(|| {
            if restart { "点声核心意外退出，正在自动重启…" } else { "点声核心已退出" }.to_string()
        });
        let data = json!({ "code": code, "restarting": restart, "message": message });
        *self.down.lock().unwrap() = Some(data.clone());
        (self.on_event)(&self.app, "core_exit", &data);
        let _ = self.app.emit("core://event", json!({ "event": "core_exit", "data": data }));
        if restart {
            let me = Arc::clone(self);
            std::thread::spawn(move || {
                std::thread::sleep(Duration::from_secs(1));
                // Not if the '重新启动核心' button already started one meanwhile. A core that
                // cannot be started is reported and retried by start().
                if !me.quitting.load(Ordering::SeqCst) && !me.is_running() {
                    let _ = me.start();
                }
            });
        }
    }

    /// Why no core runs, as the page shows it (None while one runs).
    fn down_message(&self) -> Option<String> {
        self.down.lock().unwrap().as_ref().and_then(|d| d["message"].as_str()).map(str::to_string)
    }

    /// For a page that loaded after the core went down (its 'fatal' / 'core_exit' went to
    /// nobody): {running, ready, down}. The pages ask for it themselves when their first
    /// snapshot fails; nothing re-announces the down as an event, which would lose
    /// `restarting` (an auto-restart would read as an exit for good).
    pub fn status(&self) -> Value {
        let running = self.is_running();
        let ready = self.ready.lock().unwrap().is_some();
        let down = if running { Value::Null } else { self.down.lock().unwrap().clone().unwrap_or(Value::Null) };
        json!({ "running": running, "ready": ready, "down": down })
    }

    fn write(&self, message: &Value) -> Result<(), String> {
        let message = message.clone();
        if let Some(remote) = self.remote.lock().unwrap().as_mut() {
            let message = agent_message(&message)?;
            let writer = remote.writer.as_mut().ok_or("管理员核心仍在停止")?;
            return crate::agent_pipe::write_frame(writer, &message);
        }
        let line = encode(&message)?;
        let mut running = self.running.lock().unwrap();
        if let Some(running) = running.as_mut() {
            return running
                .stdin
                .write_all(&line)
                .and_then(|_| running.stdin.flush())
                .map_err(|_| "无法向点声核心发送指令".to_string());
        }
        drop(running);
        // Why there is none, when that is known (instead of a bare '未运行').
        Err(self.down_message().unwrap_or_else(|| "点声核心未运行".into()))
    }

    /// A page is there before the first core is started: until that has come out, a request waits.
    /// "Not running" would read as a fault, and every start would open with one.
    pub async fn begun(&self, limit: Duration) {
        let end = Instant::now() + limit;
        while !self.begun.load(Ordering::SeqCst) && !self.quitting.load(Ordering::SeqCst) && Instant::now() < end {
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
    }

    pub async fn call(&self, method: &str, params: Value, timeout: Duration) -> Result<Value, String> {
        if self.remote.lock().unwrap().is_some() {
            if let Some(result) = self.local_ui_call(method, &params) { return result; }
        }
        let id = self.next_id.fetch_add(1, Ordering::SeqCst);
        let (tx, rx) = oneshot::channel();
        {
            let mut pending = self.pending.lock().unwrap();
            if pending.len() >= 64 { return Err("操作过多，请稍后再试。".into()); }
            pending.insert(id, tx);
        }
        if let Err(error) = self.write(&json!({ "id": id, "method": method, "params": params })) {
            self.pending.lock().unwrap().remove(&id);
            return Err(error);
        }
        match tokio::time::timeout(timeout, rx).await {
            Ok(Ok(result)) => result,
            Ok(Err(_)) => Err("点声核心已退出".into()),
            Err(_) => {
                self.pending.lock().unwrap().remove(&id);
                Err("点声核心响应超时".into())
            }
        }
    }

    pub async fn pause_for_maintenance(self: &Arc<Self>) -> Result<MaintenancePause<R>, String> {
        self.maintenance.compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
            .map_err(|_| "管理员副本正在维护，请稍后再试。".to_string())?;
        let token = format!("{}-{}", std::process::id(), self.next_id.fetch_add(1, Ordering::SeqCst));
        let pause = MaintenancePause { core: Arc::clone(self), resume: true };
        let core = Arc::clone(self);
        tauri::async_runtime::spawn_blocking(move || core.stop_for_switch(Duration::from_secs(55), Some(&token))).await.map_err(|e|e.to_string())??;
        Ok(pause)
    }

    /// Fire-and-forget request (visibility, diagnostics); the reply is ignored.
    pub fn notify(&self, method: &str, params: Value) {
        if self.remote.lock().unwrap().is_some() && self.local_ui_call(method, &params).is_some() { return; }
        let _ = self.write(&json!({ "id": null, "method": method, "params": params }));
    }

    /// A user's action from the tray or a hotkey: a request with its own id, so a refusal
    /// (`{'error': …}`, a core that is not running, no answer) reaches the user (see
    /// [`Self::refused`]) instead of being dropped with a fire-and-forget reply. Resolves to
    /// what was shown.
    pub fn request(
        self: &Arc<Self>,
        origin: Origin,
        method: &str,
        params: Value,
    ) -> tauri::async_runtime::JoinHandle<Option<String>> {
        let (me, method) = (Arc::clone(self), method.to_string());
        let (reason, title) = refused_action(&method, &params);
        tauri::async_runtime::spawn(async move {
            let answer = me.call(&method, params, ACTION_TIMEOUT).await;
            let problem = action_problem(&answer)?;
            if me.quitting.load(Ordering::SeqCst) {
                return None;
            }
            me.refused(origin, &reason, title, &problem);
            Some(problem)
        })
    }

    /// Tray and hotkey actions are used while the main window sits in the tray, so a refusal is
    /// the capsule's 'please wait' card (a 'refusal', as for a refused pen press). Only while
    /// the capsule is off does the main window's toast stand in ("title：why", as the core's
    /// own refusals do); a tray click then brings the window up, a hotkey never takes the focus
    /// from the app the user works in. No `quiet`: the shell plays no sound, and the capsule
    /// puts it beside a recording's card by itself.
    fn refused(&self, origin: Origin, reason: &str, title: &str, problem: &str) {
        let at = SystemTime::now().duration_since(UNIX_EPOCH).map(|t| t.as_secs_f64()).unwrap_or(0.0);
        let refusal = json!({
            "reason": reason, "title": title, "hint": problem,
            "pen_label": "", "owner_label": "", "latched": false, "at": at,
        });
        let _ = self.app.emit("core://event", json!({ "event": "refusal", "data": refusal }));
        if self.capsule.load(Ordering::SeqCst) {
            return;
        }
        let _ = self.app.emit("core://event", json!({ "event": "notice", "data": format!("{title}：{problem}") }));
        if origin == Origin::Tray {
            crate::show_main(&self.app);
        }
    }

    /// Ask the core to release microphone/HID, then make sure it is gone.
    pub fn shutdown(&self, wait: Duration) {
        self.quitting.store(true, Ordering::SeqCst);
        self.retry_gen.fetch_add(1, Ordering::SeqCst);
        let wait = if self.remote.lock().unwrap().is_some() { wait.max(Duration::from_secs(55)) } else { wait };
        let _ = self.stop_for_switch(wait, None);
    }

    pub fn is_running(&self) -> bool {
        if self.remote.lock().unwrap().as_ref().is_some_and(|r|r.writer.is_some() && !r.peer.exited()) { return true; }
        self.running.lock().unwrap().as_mut().is_some_and(|r| matches!(r.child.try_wait(), Ok(None)))
    }

    pub fn process_id(&self) -> Option<u32> {
        if let Some(remote) = self.remote.lock().unwrap().as_ref() { return (remote.core_pid != 0).then_some(remote.core_pid); }
        self.running.lock().unwrap().as_ref().map(|r|r.child.id())
    }

    pub fn agent_connected(&self) -> bool { AGENT_CONNECTED.load(Ordering::SeqCst) && self.remote.lock().unwrap().is_some() }

    fn attach_agent(self: &Arc<Self>) -> Result<(), String> {
        let copy = crate::protected::quick_status();
        if !crate::protected::task_can_start(&copy) { return Err("管理员组件需要更新，点声已使用普通模式，请重新加固。".into()); }
        // Another version's agent refuses the hello: never start one just to hear it. One already
        // waiting (the logon task's own, which opened this interface) is told all the same: refusing
        // makes it let go of its core at once, not after the 90 s it waits for an interface, and
        // until then no local core can start.
        let other_version = copy["protected_version"].as_str() != Some(env!("CARGO_PKG_VERSION"));
        if self.running.lock().unwrap().is_some() || self.exiting.load(Ordering::SeqCst) != 0 {return Err("普通核心尚未退出".into());}
        let verify = |image: &Path, _: &str| crate::protected::verify_agent_image(image, &copy);
        let mut connection = match crate::agent_pipe::connect_with(Duration::from_millis(300), verify) {
            Ok(connection) => connection,
            Err(_) if other_version => return Err(crate::agent_pipe::VERSION_MISMATCH.into()),
            Err(_) => {
                crate::elevation::start_agent_task(&copy)?;
                // The agent verifies every pinned file before it opens its pipe (a few seconds,
                // longer on a cold disk).
                crate::agent_pipe::connect_with(Duration::from_secs(45), verify)?
            }
        };
        let pid = match connection.handshake(env!("CARGO_PKG_VERSION"), true) {
            Ok(pid) => pid,
            Err(error) => {
                let peer = Arc::clone(&connection.peer);
                drop(connection.writer);
                *self.remote.lock().unwrap() = Some(Remote {writer:None,peer:Arc::clone(&peer),core_pid:0});
                drop(connection.reader);
                if peer.wait_exit(Duration::from_secs(55)) { self.remote.lock().unwrap().take(); }
                return Err(error);
            }
        };
        let peer_pid = connection.peer.pid();
        *self.remote.lock().unwrap() = Some(Remote {writer:Some(connection.writer),peer:connection.peer,core_pid:pid});
        *self.ready.lock().unwrap() = None;
        *self.down.lock().unwrap() = None;
        *self.last_fatal.lock().unwrap() = None;
        *AGENT_ERROR.lock().unwrap() = None;
        AGENT_CONNECTED.store(true, Ordering::SeqCst);
        let core = Arc::clone(self);
        if let Err(error) = std::thread::Builder::new().name("agent-reader".into()).spawn(move ||core.read_agent(connection.reader,peer_pid)) {
            AGENT_CONNECTED.store(false, Ordering::SeqCst);
            let peer = {
                let mut remote = self.remote.lock().unwrap();
                let remote = remote.as_mut().unwrap();
                remote.writer.take();
                Arc::clone(&remote.peer)
            };
            if peer.wait_exit(Duration::from_secs(55)) { self.remote.lock().unwrap().take(); }
            return Err(error.to_string());
        }
        Ok(())
    }

    fn read_agent(self: Arc<Self>, mut reader: File, pid: u32) {
        let mut input = Vec::new();
        loop {
            // Asleep until the agent sends something (or its end closes); see next_frame.
            match crate::agent_pipe::next_frame(&mut reader, &mut input, Duration::from_secs(30)) {
                Ok(Some(message)) => {
                    let Some(_ownership) = self.message_ownership() else { continue };
                    let current = self.remote.lock().unwrap().as_ref().is_some_and(|r|r.peer.pid()==pid);
                    if current {
                        self.receive(line_of(message));
                    }
                }
                Ok(None) => {}
                Err(_) => break,
            }
        }
        drop(reader);
        self.remote_exited(pid);
    }

    fn remote_exited(self: &Arc<Self>, pid: u32) {
        let peer = self.remote.lock().unwrap().as_ref().filter(|r|r.peer.pid()==pid).map(|r|Arc::clone(&r.peer));
        let Some(peer) = peer else {return};
        {
            let _ownership = self.ownership.lock().unwrap();
            let current = self.remote.lock().unwrap().as_ref().is_some_and(|r|r.peer.pid()==pid);
            if !current { return; }
            if let Some(remote) = self.remote.lock().unwrap().as_mut() { remote.writer.take(); }
            AGENT_CONNECTED.store(false, Ordering::SeqCst);
            *self.ready.lock().unwrap() = None;
            let message = "管理员连接已断开，正在确认核心退出；设置仍可使用。";
            *AGENT_ERROR.lock().unwrap() = Some(message.into());
            let data = json!({"restarting":true,"message":message});
            *self.down.lock().unwrap() = Some(data.clone());
            (self.on_event)(&self.app,"core_exit",&data);
            let _ = self.app.emit("core://event",json!({"event":"core_exit","data":data}));
        }
        if !peer.wait_exit(Duration::from_secs(55)) {
            AGENT_CONNECTED.store(false, Ordering::SeqCst);
            *AGENT_ERROR.lock().unwrap() = Some("管理员核心仍在停止，语音暂时暂停；设置仍可使用。".into());
            return;
        }
        let ownership = self.ownership.lock().unwrap();
        {
            let mut remote = self.remote.lock().unwrap();
            if remote.as_ref().is_some_and(|r|r.peer.pid()==pid) {remote.take();} else {return;}
        }
        AGENT_CONNECTED.store(false, Ordering::SeqCst);
        *self.ready.lock().unwrap() = None;
        for (_, reply) in self.pending.lock().unwrap().drain() {let _=reply.send(Err("管理员核心已退出".into()));}
        if self.quitting.load(Ordering::SeqCst) || self.maintenance.load(Ordering::SeqCst) {return;}
        let retry = {
            let mut times=self.restarts.lock().unwrap();
            times.retain(|t|t.elapsed()<Duration::from_secs(60));
            times.push(Instant::now()); times.len()<=MAX_RESTARTS
        };
        if !retry {
            self.prefer_agent.store(false, Ordering::SeqCst);
            *AGENT_ERROR.lock().unwrap()=Some("管理员核心多次退出，点声已使用普通模式，可在设置中重试连接。".into());
        }
        let data=json!({"restarting":true,"message":if retry {"管理员核心已退出，正在重新连接…"} else {"管理员核心多次退出，正在切换普通模式…"}});
        *self.down.lock().unwrap()=Some(data.clone());
        (self.on_event)(&self.app,"core_exit",&data);
        let _=self.app.emit("core://event",json!({"event":"core_exit","data":data}));
        let core=Arc::clone(self);
        drop(ownership);
        std::thread::spawn(move || {std::thread::sleep(Duration::from_secs(2)); if !core.quitting.load(Ordering::SeqCst) {let _=core.start();}});
    }

    fn stop_for_switch(&self, wait: Duration, token: Option<&str>) -> Result<(), String> {
        let _ownership = self.ownership.lock().unwrap();
        self.retry_gen.fetch_add(1, Ordering::SeqCst);
        let peer=self.remote.lock().unwrap().as_ref().map(|r|Arc::clone(&r.peer));
        if let Some(peer)=peer {
            AGENT_CONNECTED.store(false, Ordering::SeqCst);
            let message=if let Some(token)=token {json!({"id":0,"method":"elevation_maintenance","params":{"enabled":true,"token":token}})} else {json!({"id":0,"method":"shutdown","params":{}})};
            let _=self.write(&message);
            if !peer.wait_exit(wait) {return Err("管理员核心仍在停止，语音暂时暂停；设置仍可使用。".into());}
            self.remote.lock().unwrap().take();
            AGENT_CONNECTED.store(false, Ordering::SeqCst);
        }
        let _=self.write(&json!({"id":0,"method":"shutdown","params":{}}));
        let deadline=Instant::now()+wait;
        loop {
            let done=self.running.lock().unwrap().as_mut().map(|r|matches!(r.child.try_wait(),Ok(Some(_)))).unwrap_or(true);
            if done || Instant::now()>=deadline {break;}
            std::thread::sleep(Duration::from_millis(25));
        }
        {
            let mut slot = self.running.lock().unwrap();
            if let Some(running) = slot.as_mut() {
                if !matches!(running.child.try_wait(),Ok(Some(_))) {running.child.kill().map_err(|e|e.to_string())?;}
                running.child.wait().map_err(|e|e.to_string())?;
                slot.take();
            }
        }
        while self.exiting.load(Ordering::SeqCst)!=0 {
            if Instant::now()>=deadline {return Err("旧核心尚未确认退出".into());}
            std::thread::sleep(Duration::from_millis(25));
        }
        *self.ready.lock().unwrap()=None;
        for (_,reply) in self.pending.lock().unwrap().drain() {let _=reply.send(Err("点声核心已停止".into()));}
        Ok(())
    }

    /// An agent started an interface with --attach and this one received it. An attach this
    /// interface made itself already answered that agent; after a refusal (another version, an
    /// old component, a failed start) only the user's 重试连接 tries again - otherwise every
    /// refused agent would start the next one through its own --attach.
    pub fn accept_agent_offer(self: &Arc<Self>) -> Result<(), String> {
        {
            let _ownership = self.ownership.lock().unwrap();
            if self.agent_connected() || AGENT_ERROR.lock().unwrap().is_some() { return Ok(()); }
        }
        self.reconnect_agent()
    }

    pub fn reconnect_agent(self: &Arc<Self>) -> Result<(), String> {
        {
            let _ownership = self.ownership.lock().unwrap();
            if self.agent_connected() { return Ok(()); }
        }
        self.maintenance.compare_exchange(false,true,Ordering::SeqCst,Ordering::SeqCst).map_err(|_|"管理员组件正在维护".to_string())?;
        let result=self.stop_for_switch(Duration::from_secs(55),Some("reconnect"));
        if let Err(error)=result {self.maintenance.store(false,Ordering::SeqCst);return Err(error);}
        self.resume_after_maintenance(true)
    }

    pub fn resume_after_maintenance(self: &Arc<Self>, enabled: bool) -> Result<(), String> {
        if !enabled { *AGENT_ERROR.lock().unwrap() = None; }
        self.prefer_agent.store(enabled && !crate::elevation::token().elevated,Ordering::SeqCst);
        self.maintenance.store(false,Ordering::SeqCst);
        self.start()
    }

    fn local_ui_call(&self, method:&str, params:&Value) -> Option<Result<Value,String>> {
        let answer=match method {
            "open_url" => {
                let url=params["url"].as_str().unwrap_or("");
                if !allowed_url(url) {Ok(json!({"error":"只能打开 GitHub 或获取密钥的帮助页面"}))}
                else {open_target(url).map(|_|json!({"ok":true}))}
            }
            "open_diagnostics" => {
                let folder=self.runtime.join("diagnostics");
                std::fs::create_dir_all(&folder).map_err(|e|e.to_string()).and_then(|_|open_target(&folder.to_string_lossy())).map(|_|json!({"ok":true,"path":folder}))
            }
            "log_ui_error" => {
                let where_=params["where"].as_str().unwrap_or("").chars().take(20).collect::<String>();
                let detail=params["detail"].as_str().unwrap_or("").chars().take(1200).collect::<String>().replace(['\r','\n']," | ");
                let _=std::fs::create_dir_all(&self.runtime);
                let result=std::fs::OpenOptions::new().create(true).append(true).open(self.runtime.join("ui-errors.log")).and_then(|mut f|writeln!(f,"{:?} [{}] {}",SystemTime::now(),where_,detail));
                result.map(|_|json!({"ok":true})).map_err(|e|e.to_string())
            }
            _ => return None,
        };
        Some(answer)
    }

    pub fn restart(self: &Arc<Self>) -> Result<(), String> {
        if self.maintenance.load(Ordering::SeqCst) { return Err("正在维护管理员副本，语音输入已暂停。".into()); }
        self.restarts.lock().unwrap().clear();
        if self.is_running() {
            return Ok(());
        }
        self.start()
    }
}

#[cfg(test)]
#[path = "agent_client_tests.rs"]
mod agent_client_tests;

#[cfg(test)]
mod tests {
    use super::*;
    use tauri::test::{mock_app, MockRuntime};
    use tauri::{Listener, Manager};

    type Seen = Arc<Mutex<Vec<(String, Value)>>>;

    /// The core://event messages named `names` that reached the pages.
    fn told(app: &tauri::App<MockRuntime>, names: &'static [&'static str]) -> Seen {
        let shown: Seen = Arc::default();
        let log = Arc::clone(&shown);
        app.listen_any("core://event", move |event| {
            let message: Value = serde_json::from_str(event.payload()).unwrap();
            let name = message["event"].as_str().unwrap_or("");
            if names.contains(&name) {
                log.lock().unwrap().push((name.to_string(), message["data"].clone()));
            }
        });
        shown
    }

    /// A stand-in core: the project's Python (the one development builds run the core with)
    /// running `script`.
    fn fake_core(script: &'static str) -> CommandFactory {
        let python = project_root().join(".venv").join("Scripts").join("python.exe");
        assert!(python.exists(), "the tests need the project's .venv ({})", python.display());
        Box::new(move || {
            let mut command = Command::new(&python);
            command.args(["-u", "-c", script]);
            Ok(command)
        })
    }

    /// Reads requests and answers none; leaves on the shell's shutdown request.
    const IDLE: &str = "import sys\nfor line in sys.stdin.buffer:\n    if b'\"shutdown\"' in line: break";

    fn missing_core() -> CommandFactory {
        Box::new(|| Ok(Command::new(r"Z:\no-such-folder\dotvoice-core-missing.exe")))
    }

    fn scratch(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("dotvoice-core-client-{name}-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn client(name: &str, command: CommandFactory, backoff: Vec<Duration>) -> (Arc<CoreClient<MockRuntime>>, Seen, tauri::App<MockRuntime>) {
        client_in(mock_app(), name, command, backoff)
    }

    fn client_in(
        app: tauri::App<MockRuntime>,
        name: &str,
        command: CommandFactory,
        backoff: Vec<Duration>,
    ) -> (Arc<CoreClient<MockRuntime>>, Seen, tauri::App<MockRuntime>) {
        let seen: Seen = Arc::default();
        let log = Arc::clone(&seen);
        let core = CoreClient::with_command(app.handle().clone(), command, scratch(name), backoff, move |_, event, data| {
            log.lock().unwrap().push((event.to_string(), data.clone()));
        });
        (core, seen, app)
    }

    fn wait_until(what: &str, mut done: impl FnMut() -> bool) {
        let deadline = Instant::now() + Duration::from_secs(10);
        while !done() {
            assert!(Instant::now() < deadline, "timed out waiting for {what}");
            std::thread::sleep(Duration::from_millis(20));
        }
    }

    fn events(seen: &Seen, name: &str) -> Vec<Value> {
        seen.lock().unwrap().iter().filter(|(event, _)| event == name).map(|(_, data)| data.clone()).collect()
    }

    #[test]
    fn a_restart_keeps_the_crashed_cores_log() {
        // A fixed folder, reused by every run (whatever an earlier run left is replaced).
        let runtime = std::env::temp_dir().join("dotvoice-core-log-test");
        std::fs::create_dir_all(&runtime).unwrap();
        std::fs::write(runtime.join("core.log"), b"").unwrap();
        std::fs::write(runtime.join("core.prev.log"), b"an older run").unwrap();
        let read = |name: &str| std::fs::read_to_string(runtime.join(name)).unwrap();
        // The dead core's handle may still be open (and written to) when the restart comes.
        let mut first = fresh_log(&runtime).unwrap();
        first.write_all(b"Traceback: worker died").unwrap();
        let second = fresh_log(&runtime).unwrap();
        assert_eq!(read("core.prev.log"), "Traceback: worker died");
        assert_eq!(read("core.log"), "");
        // A core that wrote nothing does not wipe the earlier diagnosis.
        drop((first, second));
        drop(fresh_log(&runtime).unwrap());
        assert_eq!(read("core.prev.log"), "Traceback: worker died");
        assert_eq!(read("core.log"), "");
    }

    #[test]
    fn a_replaced_cores_reader_leaves_the_running_core_alone() {
        let id = |pid: &u32| *pid;
        // Core 7 was replaced by core 9 (the restart button and the auto-restart met).
        let mut slot = Some(9u32);
        assert_eq!(take_if_current(&mut slot, 7, id), None);
        assert_eq!(slot, Some(9), "core 9 stays, nobody waits on it");
        assert_eq!(take_if_current(&mut slot, 9, id), Some(9));
        assert_eq!(slot, None);
        // Already taken by shutdown.
        assert_eq!(take_if_current(&mut slot, 9, id), None);
    }

    #[test]
    fn events_replies_errors_and_noise() {
        assert_eq!(
            parse_line(r#"{"event":"state","data":{"phase":"idle"}}"#),
            Line::Event("state".into(), json!({"phase": "idle"}))
        );
        assert_eq!(parse_line(r#"{"id":7,"result":{"ok":true}}"#), Line::Reply(7, Ok(json!({"ok": true}))));
        assert_eq!(parse_line(r#"{"id":8,"error":"失败"}"#), Line::Reply(8, Err("失败".into())));
        // Fire-and-forget replies carry a null id and are dropped.
        assert_eq!(parse_line(r#"{"id":null,"result":1}"#), Line::Ignored);
        assert_eq!(parse_line("not json"), Line::Ignored);
        assert_eq!(parse_line(r#"{"event":"ready"}"#), Line::Event("ready".into(), json!(null)));
    }

    #[test]
    fn only_a_development_build_that_is_not_elevated_runs_another_core() {
        let evil = || Some(OsString::from(r"C:\Users\Public\evil.exe"));
        assert_eq!(core_override(false, false, evil()), None, "a release build always runs its own core");
        assert_eq!(core_override(false, true, evil()), None);
        assert_eq!(core_override(true, true, evil()), None, "never for an elevated process");
        assert_eq!(core_override(true, false, evil()), evil(), "development builds may test another core");
        assert_eq!(core_override(true, false, Some(OsString::new())), None);
        assert_eq!(core_override(true, false, None), None);
    }

    #[test]
    fn a_failed_copy_check_stops_before_any_core_process_is_created() {
        let command: CommandFactory = Box::new(|| Err("管理员副本校验失败，未启动点声核心".into()));
        let (core, seen, _app) = client("pin-refusal", command, vec![]);
        assert!(core.start().unwrap_err().starts_with("管理员副本校验失败，未启动点声核心"));
        assert!(!core.is_running());
        assert_eq!(events(&seen, "fatal").len(), 1);
    }

    #[test]
    fn a_line_over_the_cores_limit_is_refused_before_it_is_sent() {
        // {"t":"xxx…"} is 8 bytes of JSON around the text.
        let sized = |bytes: usize| json!({ "t": "x".repeat(bytes - 8) });
        assert_eq!(encode(&sized(MAX_LINE)).unwrap().len(), MAX_LINE + 1, "exactly the limit still goes, with its newline");
        assert_eq!(encode(&sized(MAX_LINE + 1)), Err(TOO_LARGE.to_string()));
        // CJK text costs three bytes a character (serde_json keeps it raw, as rpc.py counts it).
        assert!(encode(&json!({ "text": "中".repeat(350_000) })).is_err());
    }

    #[test]
    fn an_oversized_call_fails_at_once_instead_of_waiting_out_its_timeout() {
        // A core that reads everything and never answers (the real one drops such a line).
        let (core, _, _app) = client("oversized", fake_core(IDLE), vec![]);
        core.start().unwrap();
        let started = Instant::now();
        let params = json!({ "identifier": "n1", "text": "中".repeat(350_000) });
        let answer = tauri::async_runtime::block_on(core.call("update_note", params, Duration::from_secs(5)));
        assert_eq!(answer, Err(TOO_LARGE.to_string()));
        assert!(started.elapsed() < Duration::from_secs(2), "took {:?}", started.elapsed());
        assert!(core.pending.lock().unwrap().is_empty(), "no reply is waited for");
        core.shutdown(Duration::from_secs(2));
    }

    #[test]
    fn a_page_that_asks_before_the_first_start_waits_for_it() {
        let wait = |core: &Arc<CoreClient<_>>, limit| {
            let (core, started) = (Arc::clone(core), Instant::now());
            std::thread::spawn(move || { tauri::async_runtime::block_on(core.begun(limit)); started.elapsed() })
        };
        for (name, command, runs) in [("begun", fake_core(IDLE), true), ("begun-failed", missing_core(), false)] {
            let (core, _, _app) = client(name, command, vec![]);
            let asked = wait(&core, Duration::from_secs(20));
            std::thread::sleep(Duration::from_millis(150));
            assert!(!asked.is_finished(), "nothing has come out yet");
            assert_eq!(core.start().is_ok(), runs);
            assert!(asked.join().unwrap() < Duration::from_secs(15), "either way it goes on");
            assert!(wait(&core, Duration::from_secs(20)).join().unwrap() < Duration::from_secs(5), "and never waits again");
            assert_eq!(core.status()["down"].is_null(), runs, "by then the reason is known");
            core.shutdown(Duration::from_secs(2));
        }
        // A start that never comes keeps nobody for ever.
        let (core, _, _app) = client("never-begun", missing_core(), vec![]);
        assert!(wait(&core, Duration::from_millis(60)).join().unwrap() < Duration::from_secs(5));
    }

    #[test]
    fn a_core_that_cannot_start_is_reported_and_retried_until_it_runs() {
        let tries = Arc::new(AtomicU64::new(0));
        let counted = Arc::clone(&tries);
        let python = fake_core(IDLE);
        // Missing for the first two attempts (quarantined, say), then back.
        let command: CommandFactory = Box::new(move || {
            if counted.fetch_add(1, Ordering::SeqCst) < 2 { missing_core()() } else { python() }
        });
        // The first wait is long enough to look at the first report undisturbed.
        let backoff = vec![Duration::from_millis(400), Duration::from_millis(50), Duration::from_millis(50)];
        let (core, seen, app) = client("retry", command, backoff);
        let emitted: Seen = Arc::default();
        let log = Arc::clone(&emitted);
        app.listen_any("core://event", move |event| {
            let message: Value = serde_json::from_str(event.payload()).unwrap();
            log.lock().unwrap().push((message["event"].as_str().unwrap_or("").to_string(), message["data"].clone()));
        });

        let error = core.start().unwrap_err();
        assert!(error.starts_with("无法启动点声核心：找不到 dotvoice-core-missing.exe（可能被杀毒软件隔离"), "{error}");
        assert!(error.contains("秒后自动重试"), "{error}");
        // Kept for a page that loads later, and told to the shell (tray) and the pages.
        let status = core.status();
        assert_eq!(status["running"], false);
        assert_eq!(status["down"]["message"], json!(error));
        assert_eq!(status["down"]["fatal"], true);
        assert_eq!(events(&seen, "fatal"), [json!(error)]);
        assert_eq!(events(&emitted, "fatal"), [json!(error)]);
        // A page asking for a snapshot now gets the reason, not a bare '未运行'.
        let asked = tauri::async_runtime::block_on(core.call("snapshot", Value::Null, Duration::from_secs(1)));
        assert_eq!(asked, Err(error.clone()));

        wait_until("the third attempt to start the core", || core.is_running());
        assert_eq!(tries.load(Ordering::SeqCst), 3);
        assert_eq!(events(&seen, "fatal").len(), 2, "each failed attempt is reported again");
        assert_eq!(core.status()["down"], Value::Null);
        core.shutdown(Duration::from_secs(2));
    }

    #[test]
    fn retries_stop_after_the_last_backoff_step_and_a_newer_start_supersedes_them() {
        let (core, seen, _app) = client("exhausted", missing_core(), vec![Duration::from_millis(30)]);
        assert!(core.start().is_err());
        wait_until("the one retry", || events(&seen, "fatal").len() == 2);
        let last = events(&seen, "fatal").pop().unwrap();
        assert!(last.as_str().unwrap().contains("已停止自动重试"), "{last}");
        assert_eq!(core.status()["down"]["retry_in"], Value::Null);
        std::thread::sleep(Duration::from_millis(150));
        assert_eq!(events(&seen, "fatal").len(), 2, "no retries after the schedule ran out");

        // The user's restart starts a fresh schedule; the old one stands down.
        let (core, seen, _app) = client("superseded", missing_core(), vec![Duration::from_millis(80), Duration::from_millis(80)]);
        assert!(core.start().is_err());
        assert!(core.restart().is_err());
        // start + restart + the restart's two retries; the first schedule's retry never runs.
        wait_until("the restart's retries", || events(&seen, "fatal").len() >= 4);
        std::thread::sleep(Duration::from_millis(300));
        assert_eq!(events(&seen, "fatal").len(), 4);
    }

    #[test]
    fn a_core_that_exits_for_good_leaves_no_ready_snapshot_behind() {
        let script = "import json, sys\n\
            print(json.dumps({'event': 'ready', 'data': {'state': {'phase': 'idle'}, 'armed': True}}))\n\
            sys.exit(3)";
        let (core, seen, _app) = client("exit", fake_core(script), vec![]);
        // Its restart budget is spent already: this exit is the fourth within a minute.
        core.restarts.lock().unwrap().extend([Instant::now(); MAX_RESTARTS]);
        core.start().unwrap();
        wait_until("the core's exit", || !events(&seen, "core_exit").is_empty());
        assert_eq!(events(&seen, "ready").len(), 1, "it was ready once");
        assert_eq!(*core.ready.lock().unwrap(), None, "core_ready must not offer the dead core's snapshot");
        assert_eq!(events(&seen, "core_exit"), [json!({ "code": 3, "restarting": false, "message": "点声核心已退出" })]);
        assert_eq!(core.status(), json!({
            "running": false, "ready": false,
            "down": { "code": 3, "restarting": false, "message": "点声核心已退出" },
        }));
    }

    #[test]
    fn a_core_that_says_why_it_stopped_keeps_that_reason() {
        let script = "import json, sys\n\
            print(json.dumps({'event': 'fatal', 'data': '另一个点声核心正在运行'}))\n\
            sys.exit(2)";
        let (core, seen, _app) = client("fatal", fake_core(script), vec![]);
        core.restarts.lock().unwrap().extend([Instant::now(); MAX_RESTARTS]);
        core.start().unwrap();
        wait_until("the core's exit", || !events(&seen, "core_exit").is_empty());
        assert_eq!(core.status()["down"]["message"], "另一个点声核心正在运行");
        let asked = tauri::async_runtime::block_on(core.call("snapshot", Value::Null, Duration::from_secs(1)));
        assert_eq!(asked, Err("另一个点声核心正在运行".into()));
    }

    /// What the pages were told, each refusal without its time (checked to be one).
    fn drain(shown: &Seen) -> Vec<(String, Value)> {
        let taken: Vec<_> = shown.lock().unwrap().drain(..).collect();
        taken
            .into_iter()
            .map(|(name, mut data)| {
                if name == "refusal" {
                    let at = data.as_object_mut().unwrap().remove("at");
                    assert!(at.as_ref().and_then(Value::as_f64).is_some_and(|at| at > 1.6e9), "{at:?}");
                }
                (name, data)
            })
            .collect()
    }

    /// The capsule's card for a refused tray or hotkey action (they have no pen).
    fn card(reason: &str, title: &str, why: &str) -> (String, Value) {
        let data = json!({ "reason": reason, "title": title, "hint": why, "pen_label": "", "owner_label": "", "latched": false });
        ("refusal".to_string(), data)
    }

    fn toast(text: &str) -> (String, Value) {
        ("notice".to_string(), json!(text))
    }

    #[test]
    fn a_tray_or_hotkey_action_the_core_refuses_is_shown_on_the_capsule() {
        // B46: tray and hotkeys are used while the main window is in the tray, where a toast
        // expires unseen. Answers like bridge/rpc.py (the same id, the method's {'error': …} as
        // its result), says which notifications reached it ('got') and reports saved prefs.
        let script = "import json, sys\n\
            print(json.dumps({'event': 'ready', 'data': {'prefs': {'overlay': {'enabled': False}}}}))\n\
            for raw in sys.stdin.buffer:\n\
            \x20   ask = json.loads(raw)\n\
            \x20   if ask['method'] == 'shutdown': break\n\
            \x20   if ask['id'] is None:\n\
            \x20       print(json.dumps({'event': 'got', 'data': ask['method']}))\n\
            \x20       continue\n\
            \x20   if ask['method'] == 'prefs_set':\n\
            \x20       print(json.dumps({'event': 'prefs', 'data': ask['params']['patch']}))\n\
            \x20   refused = ask['method'] in ('action', 'hotkey')\n\
            \x20   answer = {'error': '正在切换语音设备，请稍后再试。'} if refused else {'ok': True}\n\
            \x20   print(json.dumps({'id': ask['id'], 'result': answer}))";
        const BUSY: &str = "正在切换语音设备，请稍后再试。";
        let (core, seen, app) = client("action", fake_core(script), vec![]);
        // Where show_main finds it, as in the app.
        app.manage(Arc::clone(&core));
        let shown = told(&app, &["refusal", "notice"]);
        let ask = |origin, method: &str, params| tauri::async_runtime::block_on(core.request(origin, method, params)).unwrap();
        let call = |method: &str, params| tauri::async_runtime::block_on(core.call(method, params, Duration::from_secs(5))).unwrap();
        let capsule = |on: bool| call("prefs_set", json!({ "patch": { "overlay": { "enabled": on } } }));
        core.start().unwrap();
        wait_until("the core's ready", || !events(&seen, "ready").is_empty());

        // The capsule is off (its ready says so): the main window's toast stands in, and a hotkey
        // leaves that window where it is (every notification sent before the ping has been
        // answered by the time the ping is).
        assert_eq!(ask(Origin::Hotkey, "hotkey", json!({ "name": "arm_toggle" })).as_deref(), Some(BUSY));
        assert_eq!(drain(&shown), [card("hotkey:arm_toggle", "未能启用 / 暂停语音", BUSY), toast("未能启用 / 暂停语音：正在切换语音设备，请稍后再试。")]);
        call("ping", Value::Null);
        assert!(events(&seen, "got").is_empty(), "no focus taken from the app the user works in");

        // Switched on: its card says it, no toast goes to the hidden main window.
        capsule(true);
        assert_eq!(ask(Origin::Tray, "action", json!({ "action": "arm" })).as_deref(), Some(BUSY));
        assert_eq!(drain(&shown), [card("action:arm", "未能启用语音输入", BUSY)]);
        assert_eq!(ask(Origin::Hotkey, "hotkey", json!({ "name": "arm_toggle" })).as_deref(), Some(BUSY));
        assert_eq!(drain(&shown), [card("hotkey:arm_toggle", "未能启用 / 暂停语音", BUSY)]);
        assert_eq!(ask(Origin::Tray, "set_mode", json!({ "value": "notes", "source": "tray" })), None, "a success says nothing");
        assert!(drain(&shown).is_empty());
        call("ping", Value::Null);
        assert!(events(&seen, "got").is_empty());

        // Off again: a tray click brings the main window up with its toast.
        capsule(false);
        assert_eq!(ask(Origin::Tray, "action", json!({ "action": "disarm" })).as_deref(), Some(BUSY));
        assert_eq!(drain(&shown), [card("action:disarm", "未能暂停语音输入", BUSY), toast("未能暂停语音输入：正在切换语音设备，请稍后再试。")]);
        wait_until("the main window to be shown", || events(&seen, "got") == [json!("set_visible")]);
        core.shutdown(Duration::from_secs(2));

        // No core at all (hotkeys stay registered after an exit): the capsule says so.
        let (idle, _, idle_app) = client("action-down", missing_core(), vec![]);
        let shown = told(&idle_app, &["refusal", "notice"]);
        let none = tauri::async_runtime::block_on(idle.request(Origin::Hotkey, "hotkey", json!({ "name": "toggle_mode" }))).unwrap();
        assert_eq!(none.as_deref(), Some("点声核心未运行"));
        assert_eq!(drain(&shown), [card("hotkey:toggle_mode", "未能切换模式", "点声核心未运行")]);
    }

    #[test]
    fn a_refused_action_names_what_did_not_happen() {
        let named = |method: &str, params: Value| refused_action(method, &params);
        assert_eq!(named("action", json!({ "action": "arm" })), ("action:arm".into(), "未能启用语音输入"));
        assert_eq!(named("action", json!({ "action": "disarm" })), ("action:disarm".into(), "未能暂停语音输入"));
        assert_eq!(named("set_mode", json!({ "value": "input", "source": "tray" })), ("set_mode:input".into(), "未能切换到「输入到光标」"));
        assert_eq!(named("set_mode", json!({ "value": "notes", "source": "tray" })), ("set_mode:notes".into(), "未能切换到「留作笔记」"));
        assert_eq!(named("hotkey", json!({ "name": "toggle_mode" })), ("hotkey:toggle_mode".into(), "未能切换模式"));
        assert_eq!(named("hotkey", json!({ "name": "arm_toggle" })), ("hotkey:arm_toggle".into(), "未能启用 / 暂停语音"));
        // A hotkey name from a newer or older prefs file.
        assert_eq!(named("hotkey", json!({ "name": "quick_note" })), ("hotkey:quick_note".into(), "这次操作没有执行"));
    }

    #[test]
    fn a_page_that_loads_while_the_core_restarts_is_not_told_it_exited_for_good() {
        // The shell's own core_call, invoked as the main page invokes it.
        let app = tauri::test::mock_builder()
            .invoke_handler(tauri::generate_handler![crate::core_call])
            .build(tauri::test::mock_context(tauri::test::noop_assets()))
            .unwrap();
        // Dies at once, as a crash would; its restart budget is not spent.
        let (core, seen, app) = client_in(app, "reload", fake_core("import sys\nsys.exit(1)"), vec![]);
        app.manage(Arc::clone(&core));
        let main = tauri::WebviewWindowBuilder::new(&app, "main", Default::default()).build().unwrap();
        let shown = told(&app, &["fatal", "core_exit"]);
        core.start().unwrap();
        wait_until("the crash", || !events(&seen, "core_exit").is_empty());
        let restarting = json!({ "code": 1, "restarting": true, "message": "点声核心意外退出，正在自动重启…" });
        assert_eq!(drain(&shown), [("core_exit".to_string(), restarting.clone())]);

        // The page reloads (F5, a WebView2 renderer restart) in the second before the restart.
        let request = tauri::webview::InvokeRequest {
            cmd: "core_call".into(),
            callback: tauri::ipc::CallbackFn(0),
            error: tauri::ipc::CallbackFn(1),
            url: "http://tauri.localhost".parse().unwrap(),
            body: tauri::ipc::InvokeBody::Json(json!({ "method": "snapshot", "params": null })),
            headers: Default::default(),
            invoke_key: tauri::test::INVOKE_KEY.to_string(),
        };
        let asked = tauri::test::get_ipc_response(&main, request).map(|body| body.deserialize::<Value>().unwrap());
        let status = core.status();
        // No restart behind the test's back.
        core.quitting.store(true, Ordering::SeqCst);
        assert_eq!(asked, Err(json!("点声核心意外退出，正在自动重启…")));
        // Not a 'fatal', which the page shows as an exit for good (点下方按钮重新启动核心) and
        // which made it skip its own core_status read: that one keeps `restarting`.
        assert!(drain(&shown).is_empty(), "nothing re-announced");
        assert_eq!(status, json!({ "running": false, "ready": false, "down": restarting }));
    }

    #[test]
    fn a_core_that_will_not_start_is_explained_in_words_the_user_can_act_on() {
        let core = OsStr::new(r"C:\Users\a\AppData\Local\Programs\DotVoice\core\dotvoice-core.exe");
        let missing = std::io::Error::from(ErrorKind::NotFound);
        assert_eq!(spawn_problem(core, &missing), "找不到 dotvoice-core.exe（可能被杀毒软件隔离，或安装不完整，请重新安装）");
        let denied = std::io::Error::from_raw_os_error(5);
        assert_eq!(spawn_problem(core, &denied), "dotvoice-core.exe 被系统或杀毒软件阻止运行");
        let virus = std::io::Error::from_raw_os_error(225);
        assert_eq!(spawn_problem(core, &virus), "dotvoice-core.exe 被杀毒软件拦截，请在杀毒软件里恢复并信任点声");
        let other = std::io::Error::other("管道已结束");
        assert_eq!(spawn_problem(core, &other), "管道已结束");
    }

    #[test]
    fn action_problems_come_from_errors_and_error_results_only() {
        assert_eq!(action_problem(&Ok(json!({ "ok": true }))), None);
        assert_eq!(action_problem(&Ok(json!({ "value": "notes", "pending": null }))), None);
        assert_eq!(action_problem(&Ok(json!({ "error": "" }))), None);
        assert_eq!(action_problem(&Ok(json!({ "error": "未知快捷键" }))).as_deref(), Some("未知快捷键"));
        assert_eq!(action_problem(&Err("点声核心响应超时".into())).as_deref(), Some("点声核心响应超时"));
    }
}
