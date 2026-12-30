// Release builds use the GUI subsystem: no console window.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod agent;
mod agent_pipe;
mod appearance;
mod backdrop;
mod core_client;
mod elevation;
mod magnifier;
mod overlay;
mod protected;
mod rest;
mod shortcut;
mod smoke;
mod stage;
mod tray;
mod verified;
mod winstyle;

use core_client::{CoreClient, Origin};
use magnifier::Magnifier;
use stage::StageState;
use overlay::{OverlayState, Rect};
use serde_json::{json, Value};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::Duration;
use tauri::{AppHandle, Emitter, Manager, RunEvent, Runtime, WindowEvent};
use tauri_plugin_global_shortcut::{GlobalShortcutExt, ShortcutState};

/// The agent starts the ordinary UI with `--hidden`; normal shortcuts show it.
static START_HIDDEN: OnceLock<bool> = OnceLock::new();

fn start_hidden() -> bool {
    *START_HIDDEN.get_or_init(|| {
        std::env::args().any(|a| a == elevation::HIDDEN)
    })
}

/// A start into the tray: its window, which nobody sees, must not take the keyboard from the one in
/// use (a web view asks for it as it is made). Opened later, it gets the keyboard as always.
fn ask_no_focus(config: &mut tauri::Config) {
    for window in &mut config.app.windows { window.focus = false; }
}

/// A normal start: the page load has shown the main window once (after that, a hidden
/// window means the user put it in the tray).
static PAGE_SHOWN: AtomicBool = AtomicBool::new(false);
static ELEVATION_CHECKED: AtomicBool = AtomicBool::new(false);
static LISTENING_PAGES: std::sync::atomic::AtomicU8 = std::sync::atomic::AtomicU8::new(0);
/// (title, words) the shell said before both pages could hear it.
static EARLY_CARDS: Mutex<Vec<(String, String)>> = Mutex::new(Vec::new());

/// Show the main window on its first finished page load only: Started comes before any CSS
/// or script (an empty frame with just its shadow), and a later load keeps the tray choice.
fn first_page_load(label: &str, finished: bool, hidden: bool, shown: &AtomicBool) -> bool {
    label == "main" && finished && !hidden && !shown.swap(true, Ordering::SeqCst)
}

pub fn show_main<R: Runtime>(app: &AppHandle<R>) {
    let handle = app.clone();
    rest::drawn_first(app, "main", move || {
        if let Some(window) = handle.get_webview_window("main") {
            let _ = window.unminimize();
            let _ = window.show();
            let _ = window.set_focus();
        }
        // A second start can arrive while setup still builds the windows, before the core is
        // managed (it starts visible anyway).
        if let Some(core) = handle.try_state::<Arc<CoreClient<R>>>() {
            core.notify("set_visible", json!({ "visible": true }));
        }
    });
}

/// A relauncher already waits to start DotVoice again once this instance is gone.
static RELAUNCH_QUEUED: AtomicBool = AtomicBool::new(false);

#[derive(Debug, PartialEq)]
enum SecondStart {
    Show,
    Relaunch,
    Ignore,
}

/// A second start (the single-instance hand-over). `quitting` is None until setup has
/// managed the core. While quitting, the start must not be swallowed: once, a relauncher
/// starts DotVoice again after this instance is gone.
fn second_start(quitting: Option<bool>, queued: &AtomicBool) -> SecondStart {
    if quitting != Some(true) {
        return SecondStart::Show;
    }
    if queued.swap(true, Ordering::SeqCst) { SecondStart::Ignore } else { SecondStart::Relaunch }
}

fn on_second_start<R: Runtime>(app: &AppHandle<R>) {
    let quitting = app.try_state::<Arc<CoreClient>>().map(|core| core.quitting.load(Ordering::SeqCst));
    match second_start(quitting, &RELAUNCH_QUEUED) {
        SecondStart::Show => show_main(app),
        SecondStart::Relaunch => {
            if elevation::spawn_relauncher(elevation::Relaunch::Normal).is_err() {
                RELAUNCH_QUEUED.store(false, Ordering::SeqCst);
            }
        }
        SecondStart::Ignore => {}
    }
}

fn on_agent_attach(app: &AppHandle) {
    let Some(core) = app.try_state::<Arc<CoreClient>>() else { return; };
    if core.quitting.load(Ordering::SeqCst) || core.agent_connected() { return; }
    let core = Arc::clone(&core);
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        let result = async {
            refuse_while_busy(&core).await?;
            tauri::async_runtime::spawn_blocking(move || core.accept_agent_offer()).await.map_err(|e|e.to_string())?
        }.await;
        if let Err(error) = result { elevation_warning(&app, &error); }
    });
}

pub fn quit(app: &AppHandle) {
    let core = Arc::clone(&app.state::<Arc<CoreClient>>());
    // Before anything else: a start from now on is relaunched, not shown by this instance.
    core.quitting.store(true, Ordering::SeqCst);
    shortcut::quitting(app);
    tray::quitting_now(app);
    let app = app.clone();
    std::thread::spawn(move || {
        // Includes an in-flight device handoff, audio release and Tidepool restore.
        core.shutdown(Duration::from_secs(45));
        app.exit(0);
    });
}

/// The hotkey map last applied, and its (name, accelerator) entries that did not register.
type AppliedHotkeys = Option<(Option<Value>, Vec<(String, String)>)>;

/// 'prefs' arrives on every settings change and zoom step; re-registering an unchanged map
/// would repeat its "cannot register" notice each time.
static LAST_HOTKEYS: Mutex<AppliedHotkeys> = Mutex::new(None);

/// The (name, accelerator) entries of a hotkey map that are set.
fn hotkey_entries(map: Option<&Value>) -> impl Iterator<Item = (&String, &str)> {
    map.and_then(Value::as_object)
        .into_iter()
        .flatten()
        .filter_map(|(name, accelerator)| Some((name, accelerator.as_str().filter(|a| !a.is_empty())?)))
}

/// Apply `prefs.hotkeys` through `register(name, accelerator)` when the map changed, after
/// `unregister(accelerator)` for each one the previous map actually registered. One at a
/// time, never the plugin's unregister_all: that one holds the plugin's lock while it waits
/// for the main thread, whose WM_HOTKEY handler may be waiting for that very lock (B43).
/// An unchanged map only retries its failed entries, silently (the program that held a key
/// may have closed). Returns the new failures as (accelerator, error).
fn sync_hotkeys(
    last: &Mutex<AppliedHotkeys>,
    prefs: &Value,
    mut unregister: impl FnMut(&str),
    mut register: impl FnMut(&str, &str) -> Result<(), String>,
) -> Vec<(String, String)> {
    let wanted = prefs.get("hotkeys").cloned();
    let mut last = last.lock().unwrap();
    if let Some((_, failed)) = last.as_mut().filter(|applied| applied.0 == wanted) {
        failed.retain(|(name, accelerator)| register(name.as_str(), accelerator.as_str()).is_err());
        return Vec::new();
    }
    if let Some((applied, failed)) = last.as_ref() {
        for (name, accelerator) in hotkey_entries(applied.as_ref()) {
            if !failed.iter().any(|(n, a)| n == name && a == accelerator) {
                unregister(accelerator);
            }
        }
    }
    let (mut failed, mut errors) = (Vec::new(), Vec::new());
    for (name, accelerator) in hotkey_entries(wanted.as_ref()) {
        if let Err(error) = register(name, accelerator) {
            failed.push((name.clone(), accelerator.to_string()));
            errors.push((accelerator.to_string(), error));
        }
    }
    *last = Some((wanted, failed));
    errors
}

/// Why an accelerator did not register, in the page's language (global-hotkey's errors are
/// English Debug text). A combination that parses fails because something already holds it.
fn hotkey_problem(accelerator: &str) -> &'static str {
    if accelerator.parse::<tauri_plugin_global_shortcut::Shortcut>().is_err() {
        "按键组合无法识别"
    } else {
        "已被其他程序或另一项快捷键占用，请换一个组合"
    }
}

/// 'ready' and 'prefs' arrive on the core-reader thread; hotkeys change on the main thread
/// (B43). There the plugin's register/unregister run inline instead of posting to the main
/// thread and blocking, so nothing waits on the main thread while a WM_HOTKEY queued ahead
/// of it waits on the plugin. Tasks run in order, so a newer map is applied last.
fn apply_hotkeys_on_main(app: &AppHandle, prefs: &Value) {
    let (handle, prefs) = (app.clone(), prefs.clone());
    let _ = app.run_on_main_thread(move || apply_hotkeys(&handle, &prefs));
}

/// Register the user's global shortcuts; an invalid one is reported, not fatal.
fn apply_hotkeys(app: &AppHandle, prefs: &Value) {
    let shortcuts = app.global_shortcut();
    let unregister = |accelerator: &str| {
        let _ = shortcuts.unregister(accelerator);
    };
    let errors = sync_hotkeys(&LAST_HOTKEYS, prefs, unregister, |name, accelerator| {
        let name = name.to_string();
        shortcuts
            .on_shortcut(accelerator, move |app, _shortcut, event| {
                if event.state() == ShortcutState::Pressed {
                    // With an id: a refusal (no core, a switch still running) shows on the capsule.
                    app.state::<Arc<CoreClient>>().request(Origin::Hotkey, "hotkey", json!({ "name": name }));
                }
            })
            .map_err(|error| error.to_string())
    });
    for (accelerator, error) in errors {
        let words = format!("快捷键 {accelerator} 无法注册：{}", hotkey_problem(&accelerator));
        // In the tray (every logon start) nobody sees the main window's toast: the capsule says it.
        if app.get_webview_window("main").is_some_and(|w| w.is_visible().unwrap_or(false)) {
            let _ = app.emit("core://event", json!({ "event": "notice", "data": words }));
        } else {
            capsule_card(app, "快捷键没有生效", &words);
        }
        // The raw reason, for diagnosis only (runtime/ui-errors.log).
        if let Some(core) = app.try_state::<Arc<CoreClient>>() {
            core.notify("log_ui_error", json!({ "where": "hotkey", "detail": format!("{accelerator}: {error}") }));
        }
    }
}

/// The phase the tray and the live shortcuts show: the core's own, or "waiting" - the voice is on and
/// waits for a pen's receiver to be plugged in (nothing is wrong, and it is not paused either).
fn shown_phase(state: &Value) -> &str {
    if state["waiting"] == "pen" { "waiting" } else { state["phase"].as_str().unwrap_or("disconnected") }
}

/// Core events that the shell itself acts on (tray, hotkeys, overlay position).
fn on_core_event(app: &AppHandle, event: &str, data: &Value) {
    match event {
        "elevation_notice" => elevation_warning(app, data.as_str().unwrap_or_default()),
        "ready" => {
            reconcile_elevation(app, data["prefs"]["general"]["run_elevated"].as_bool());
            let phase = shown_phase(&data["state"]);
            shortcut::apply_prefs(app, &data["prefs"]);
            if let Some(zoom) = data["prefs"]["present"]["zoom"].as_f64() {
                magnifier::set_zoom(zoom);
            }
            tray::update_phase(app, phase, data["armed"].as_bool().unwrap_or(false));
            tray::update_mode(app, data["destination"].as_str().unwrap_or("input"));
            rest::keep(app, "stage", data["destination"] == "present");
            tray::set_core_available(app, true);
            tray::set_elevation_failed(app, data["prefs"]["general"]["run_elevated"] == true && !core_client::agent_status().0);
            apply_hotkeys_on_main(app, &data["prefs"]);
            appearance::apply(app, &data["prefs"]);
            overlay::apply_prefs(app, &data["prefs"]);
            // A core restarted while the window sits in the tray starts visible: tell it. Not
            // before the page load first shows the window on a normal start (that would hide it).
            let hidden = app.get_webview_window("main").and_then(|w| w.is_visible().ok()) == Some(false);
            if hidden && (start_hidden() || PAGE_SHOWN.load(Ordering::SeqCst)) {
                if let Some(core) = app.try_state::<Arc<CoreClient>>() {
                    core.notify("set_visible", json!({ "visible": false }));
                }
            }
        }
        "state" => {
            tray::update_phase(app, shown_phase(data), data["armed"].as_bool().unwrap_or(false));
        }
        "mode" => {
            if let Some(value) = data["value"].as_str() {
                tray::update_mode(app, value);
                rest::keep(app, "stage", value == "present");
                if value != "present" {
                    app.state::<Magnifier>().stop();
                    stage::hide(app);
                }
            }
        }
        "pointer" => {
            let active = data["active"].as_bool().unwrap_or(false);
            let tool = data["tool"].as_str().unwrap_or("");
            let magnifier = tool == "magnifier";
            stage::pointer(
                app,
                tool,
                active,
                data["latched"].as_bool().unwrap_or(false),
                data["hide_cursor"].as_bool().unwrap_or(false),
            );
            if let Some(zoom) = data["zoom"].as_f64() {
                magnifier::set_zoom(zoom);
            }
            if magnifier {
                if active { app.state::<Magnifier>().start() } else { app.state::<Magnifier>().stop() }
            } else if active {
                stage::show(app);
            }
            // The stage page asks to be hidden once nothing is drawn (stage_idle).
        }
        "magnifier" => {
            if let Some(zoom) = data["zoom"].as_f64() {
                magnifier::set_zoom(zoom);
            }
        }
        "annotate" => {
            let down = data["down"].as_bool() == Some(true);
            stage::annotate(app, down);
            if down {
                stage::show(app);
            }
        }
        "prefs" => {
            if data["general"]["run_elevated"] == true && !ELEVATION_CHECKED.load(Ordering::SeqCst) {
                reconcile_elevation(app, Some(true));
            }
            // The tray's "（管理员核心未连接）" follows the setting too, as on "ready": switched off, a new
            // core's ready snapshot still said on, and the warning stayed (until 0.14.12).
            if data["general"]["run_elevated"].is_boolean() {
                tray::set_elevation_failed(app, data["general"]["run_elevated"] == true && !core_client::agent_status().0);
            }
            if let Some(zoom) = data["present"]["zoom"].as_f64() {
                magnifier::set_zoom(zoom);
            }
            apply_hotkeys_on_main(app, data);
            appearance::apply(app, data);
            shortcut::apply_prefs(app, data);
            overlay::apply_prefs(app, data);
        }
        // A core that died mid-presentation can no longer release its tools.
        "core_exit" => {
            app.state::<Magnifier>().stop();
            stage::hide(app);
            // Not "ready" any more; the next core's ready snapshot sets the real state.
            tray::update_phase(app, "core_down", false);
            tray::set_core_available(app, false);
            tray::set_elevation_failed(app, core_client::agent_status().1.is_some());
        }
        // No core could be started (the shell's report, retried on a schedule), or a core
        // said why it stops (its core_exit follows).
        "fatal" => {
            reconcile_elevation(app, None);
            tray::update_phase(app, "core_down", false);
            tray::set_core_available(app, false);
            tray::set_elevation_failed(app, core_client::agent_status().1.is_some());
        }
        _ => {}
    }
}

/// A page's request. A page that (re)loads while no core runs fails its first snapshot with
/// the reason and reads the rest from core_status (whether the shell is restarting the core);
/// nothing is replayed to it as an event.
#[tauri::command]
async fn core_call<R: Runtime>(window: tauri::WebviewWindow<R>, method: String, params: Option<Value>) -> Result<Value, String> {
    page_listens(window.app_handle(), window.label());
    let core = Arc::clone(&window.state::<Arc<CoreClient<R>>>());
    // Longer than an administrator core may take to answer on a cold disk (attach_agent: 45 s).
    core.begun(Duration::from_secs(120)).await;
    // Tidepool hand-off may legitimately wait up to ~20 s for its receiver.
    core.call(&method, params.unwrap_or(Value::Null), Duration::from_secs(40)).await
}

/// The running core's ready snapshot; None once that core has exited (B45).
#[tauri::command]
fn core_ready(core: tauri::State<'_, Arc<CoreClient>>) -> Option<Value> {
    core.ready.lock().unwrap().clone()
}

/// {running, ready, down}: why no core runs ({message, fatal, retry_in} when none could be
/// started, {message, code, restarting} after an exit), for a page that loads afterwards.
#[tauri::command]
fn core_status(core: tauri::State<'_, Arc<CoreClient>>) -> Value {
    core.status()
}

/// Not on the main thread: connecting to the administrator core takes seconds, and every window waited.
#[tauri::command]
async fn core_restart(app: AppHandle) -> Result<(), String> {
    let core = Arc::clone(&app.state::<Arc<CoreClient>>());
    tauri::async_runtime::spawn_blocking(move || core.restart()).await.map_err(|e| e.to_string())?
}

#[tauri::command]
fn overlay_show(window: tauri::WebviewWindow) {
    if overlay::is_overlay(window.label()) { overlay::show(&window); }
}

#[tauri::command]
fn overlay_hide(window: tauri::WebviewWindow) {
    if overlay::is_overlay(window.label()) { overlay::hide(&window); }
}

#[tauri::command]
fn overlay_interactive(window: tauri::WebviewWindow, rect: Option<Rect>) {
    overlay::set_interactive(&window, rect);
}

/// Downscaled screen pixels behind the (still transparent) capsule window, for
/// the liquid-glass material. Raw bytes: [w u32][h u32][RGBA…].
#[tauri::command]
fn overlay_backdrop(window: tauri::WebviewWindow, width: Option<u32>) -> Result<tauri::ipc::Response, String> {
    if !overlay::is_overlay(window.label()) { return Err("no overlay".into()) }
    backdrop::capture(&window, width.unwrap_or(200))
        .map(tauri::ipc::Response::new)
        .ok_or_else(|| "capture failed".into())
}

#[tauri::command]
fn overlay_layout(window: tauri::WebviewWindow) -> overlay::Layout { overlay::layout(&window) }

#[tauri::command]
fn overlay_snapshot(app: AppHandle) -> Option<overlay::PublishedModel> { overlay::snapshot(&app) }

#[tauri::command]
fn overlay_publish(window: tauri::WebviewWindow, model: Value) -> Result<overlay::PublishedModel, String> {
    overlay::publish(&window, model)
}

#[tauri::command]
fn overlay_action(window: tauri::WebviewWindow, action: Value) -> Result<(), String> { overlay::action(&window, action) }

#[tauri::command]
fn overlay_monitors(app: AppHandle) -> Result<Vec<overlay::MonitorInfo>, String> {
    let window = app.get_webview_window("overlay").ok_or("胶囊窗口尚未就绪")?;
    overlay::monitors(&window)
}

#[tauri::command]
async fn overlay_reset_position(app: AppHandle) -> Result<(), String> {
    let core = Arc::clone(&app.state::<Arc<CoreClient>>());
    let result = core.call("prefs_set", json!({"patch": {"overlay": {"position": null, "positions": {}}}}), Duration::from_secs(10)).await?;
    if let Some(error) = result["error"].as_str() { return Err(error.to_string()) }
    overlay::apply_prefs(&app, &result);
    overlay::reset_placement(&app);
    Ok(())
}

#[tauri::command]
fn stage_idle(app: AppHandle) {
    stage::hide_if_idle(&app);
}

/// A page awake again has drawn what is true now (lib/rest.ts).
#[tauri::command]
fn view_drawn(window: tauri::WebviewWindow, views: tauri::State<rest::Views>) {
    views.drawn(window.label());
}

#[tauri::command]
fn show_main_window(app: AppHandle) {
    show_main(&app);
}

#[tauri::command]
fn hide_main_window(app: AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.hide();
        rest::later(&app, "main");
    }
    if let Some(core) = app.try_state::<Arc<CoreClient>>() {
        core.notify("set_visible", json!({ "visible": false }));
    }
}

fn is_smoke() -> bool {
    std::env::args().any(|a| a == "--smoke")
}

/// prefs general.run_elevated mirrors whether the logon task exists for this DotVoice.exe
/// (it is gone after an uninstall, or was deleted by hand): the task is the truth.
fn begin_elevation_watch(used: bool, started: &AtomicBool) -> bool {
    used && !started.swap(true, Ordering::SeqCst)
}

fn end_elevation_watch(started: &AtomicBool, used: impl FnOnce() -> bool) -> bool {
    started.store(false, Ordering::SeqCst);
    used()
}

fn reconcile_elevation(app: &AppHandle, saved: Option<bool>) {
    if is_smoke() {
        return;
    }
    let app = app.clone();
    std::thread::spawn(move || {
        if !protected::in_use(saved == Some(true)) { return; }
        let task = elevation::query_task() == elevation::TaskState::Ours;
        if saved != Some(task) {
            app.state::<Arc<CoreClient>>()
                .notify("prefs_set", json!({ "patch": { "general": { "run_elevated": task } } }));
        }
        if begin_elevation_watch(true, &ELEVATION_CHECKED) {
            let mut revision = protected::source_revision();
            offer_elevation_refresh(&app);
            loop {
                std::thread::sleep(Duration::from_secs(30));
                if app.state::<Arc<CoreClient>>().quitting.load(Ordering::SeqCst) { break; }
                if !protected::in_use(false) {
                    if end_elevation_watch(&ELEVATION_CHECKED, || protected::in_use(false)) {
                        reconcile_elevation(&app, None);
                    }
                    break;
                }
                let next = protected::source_revision();
                if next != revision {
                    revision = next;
                    offer_elevation_refresh(&app);
                }
            }
        }
    });
}

fn elevation_warning(app: &AppHandle, message: &str) { capsule_card(app, "管理员启动设置", message); }

/// A page asks the core something only once its listener is there: what waited for both goes out now.
fn page_listens<R: Runtime>(app: &AppHandle<R>, label: &str) {
    let bit = match label { "main" => 1, "overlay" => 2, _ => return };
    let before = LISTENING_PAGES.fetch_or(bit, Ordering::SeqCst);
    if before == 3 || before | bit != 3 { return; }
    let early = std::mem::take(&mut *EARLY_CARDS.lock().unwrap());
    for (title, words) in early { capsule_card(app, &title, &words); }
}

/// Say something of the shell's own in the main window and on the capsule.
fn capsule_card<R: Runtime>(app: &AppHandle<R>, title: &str, message: &str) {
    {
        let mut early = EARLY_CARDS.lock().unwrap();
        if LISTENING_PAGES.load(Ordering::SeqCst) != 3 {
            early.push((title.to_string(), message.to_string()));
            return;
        }
    }
    let _ = app.emit("core://event", json!({"event":"notice","data":message}));
    let _ = app.emit("core://event", json!({"event":"refusal","data":{
        "reason":"elevation-protection", "title":title, "hint":message,
        "pen_label":"", "owner_label":"", "latched":false,
        "at":std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d|d.as_secs_f64()).unwrap_or(0.0)
    }}));
}

fn offer_elevation_refresh(app: &AppHandle) {
    let Some(copy) = elevation::refresh_status(&app.state::<Arc<CoreClient>>()) else { return; };
    if copy["offer_pending"] != true { return; }
    let text = elevation_offer_text(&copy);
    let owner = app.get_webview_window("main").and_then(|w|w.hwnd().ok()).map(|h|h.0 as isize).unwrap_or(0);
    let wide = |s: &str| s.encode_utf16().chain(std::iter::once(0)).collect::<Vec<_>>();
    let accepted = elevation_offer_accepted(|| unsafe { windows_sys::Win32::UI::WindowsAndMessaging::MessageBoxW(owner as _, wide(&text).as_ptr(), wide("点声 · 更新管理员组件").as_ptr(), windows_sys::Win32::UI::WindowsAndMessaging::MB_YESNO | windows_sys::Win32::UI::WindowsAndMessaging::MB_ICONQUESTION | windows_sys::Win32::UI::WindowsAndMessaging::MB_DEFBUTTON2) }, || protected::remember_offer(&copy));
    if !accepted {
        elevation_warning(app, "点声已使用普通模式，可稍后在设置中更新管理员组件。");
        return;
    }
    show_main(app);
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        if let Err(error) = elevation_refresh(app.clone()).await { elevation_warning(&app, &error); }
    });
}

/// Only an explicit No consumes the prompt. A shutdown while it is open, or a
/// failed MessageBoxW, must leave it available next time; Yes waits for maintenance.
fn elevation_offer_accepted(ask: impl FnOnce() -> i32, remember: impl FnOnce()) -> bool {
    let answer = ask();
    if answer == windows_sys::Win32::UI::WindowsAndMessaging::IDNO { remember(); }
    answer == windows_sys::Win32::UI::WindowsAndMessaging::IDYES
}

fn elevation_offer_text(copy: &Value) -> String {
    if copy["agent_capable"] != true {
        let version = copy["source_version"].as_str().map(|v| format!("到 {v} ")).unwrap_or_default();
        format!("管理员组件需要更新{version}才能用于管理员窗口。现在更新吗？\n\n会出现一次 Windows 管理员确认。选择“否”时，点声以普通权限运行。")
    } else {
        // The agent serves only its own version, so the old components cannot be kept in use.
        format!("管理员组件可更新到版本 {}。现在更新吗？\n\n会出现一次 Windows 管理员确认。选择“否”时，点声以普通权限运行，可稍后在设置中更新。", copy["source_version"].as_str().unwrap_or("?"))
    }
}

/// Settings → 通用 → 兼容管理员权限窗口: elevated or not, possible or not, the task.
#[tauri::command]
async fn elevation_status() -> Result<Value, String> {
    let smoke = is_smoke();
    tauri::async_runtime::spawn_blocking(move || elevation::status(smoke)).await.map_err(|e| e.to_string())
}

async fn refuse_while_busy(core: &CoreClient) -> Result<(), String> {
    if let Ok(snapshot) = core.call("snapshot", Value::Null, Duration::from_secs(10)).await {
        if matches!(snapshot["state"]["phase"].as_str(), Some("starting" | "recording" | "processing")) {
            return Err("正在录音或识别，请等本段结束后再切换".into());
        }
    }
    Ok(())
}

/// The interface stays alive while the core changes ownership.
#[tauri::command]
async fn elevation_restart(app: AppHandle) -> Result<Value, String> {
    if is_smoke() { return Err("界面自检模式不更改管理员设置。".into()); }
    let core = Arc::clone(&app.state::<Arc<CoreClient>>());
    refuse_while_busy(&core).await?;
    let reconnect = Arc::clone(&core);
    tauri::async_runtime::spawn_blocking(move || reconnect.reconnect_agent()).await.map_err(|e|e.to_string())??;
    Ok(json!({"restarting":false,"connected":core.agent_connected(),"warning":core_client::agent_status().1}))
}

async fn change_elevation(app: AppHandle, op: elevation::TaskOp, enabled: bool) -> Result<Value, String> {
    let core = Arc::clone(&app.state::<Arc<CoreClient>>());
    refuse_while_busy(&core).await?;
    let pause = core.pause_for_maintenance().await?;
    let owner = app.get_webview_window("main").and_then(|w|w.hwnd().ok()).map(|h|h.0 as isize).unwrap_or(0);
    tauri::async_runtime::spawn_blocking(move || elevation::change_task(op, owner)).await.map_err(|e|e.to_string())??;
    pause.retain();
    let resume = Arc::clone(&core);
    tauri::async_runtime::spawn_blocking(move || resume.resume_after_maintenance(enabled)).await.map_err(|e|e.to_string())??;
    core.notify("prefs_set", json!({"patch":{"general":{"run_elevated":enabled}}}));
    Ok(json!({"restarting":false,"connected":core.agent_connected(),"warning":core_client::agent_status().1}))
}

#[tauri::command]
async fn elevation_refresh(app: AppHandle) -> Result<Value, String> {
    if is_smoke() { return Err("界面自检模式不更改管理员设置。".into()); }
    let copy = tauri::async_runtime::spawn_blocking(|| elevation::status(false)).await.map_err(|e|e.to_string())?;
    let op = elevation_refresh_op(&copy)?;
    let result = change_elevation(app, op, true).await;
    if result.is_ok() || result.as_ref().is_err_and(|e| elevation::cancelled(e)) {
        protected::remember_offer(&copy);
    } else {
        protected::forget_offer();
    }
    result
}

#[tauri::command]
async fn elevation_set(app: AppHandle, enabled: bool) -> Result<Value, String> {
    if is_smoke() { return Err("界面自检模式不更改管理员设置。".into()); }
    if enabled && !elevation::token().can_elevate { return Err("当前 Windows 账户不是管理员，无法开启管理员核心".into()); }
    change_elevation(app, if enabled {elevation::TaskOp::Create} else {elevation::TaskOp::Delete}, enabled).await
}

fn elevation_refresh_op(copy: &Value) -> Result<elevation::TaskOp, String> {
    if copy["source_verified"] == true && copy["task"] == "ours" {
        return Ok(if copy["agent_capable"] != true {elevation::TaskOp::Create} else {elevation::TaskOp::Refresh});
    }
    Err("没有找到已校验的更新或修复来源，管理员组件未更改".into())
}

fn main() {
    protected::prepare_process();
    // `--elevation-task …` (elevated, from a UAC prompt) and `--relaunch …` are helper runs
    // for 兼容管理员权限窗口: they do their one job and exit, never becoming an instance.
    if let Some(code) = elevation::run_helper() {
        std::process::exit(code);
    }
    // The task never reaches Tauri, WebView, the tray or single-instance UI setup.
    if std::env::args().any(|a| a == elevation::FROM_TASK) {
        if let Err(error) = agent::run() { eprintln!("{error}"); std::process::exit(1); }
        return;
    }
    if std::env::args().any(|a| a == "--agent-stop") {
        let result = agent_pipe::connect(Duration::from_secs(3)).and_then(|mut connection| {
            connection.stop_only(env!("CARGO_PKG_VERSION"), &format!("uninstall-{}", std::process::id()))?;
            if connection.peer.wait_exit(Duration::from_secs(55)) {Ok(())} else {Err("管理员核心仍在停止".into())}
        });
        std::process::exit(if result.is_ok() {0} else {1});
    }
    if let Some(code) = smoke::run_cleanup_helper() { std::process::exit(code); }
    let smoke = std::env::args().any(|a| a == "--smoke");
    if let Err(error) = protected::runtime_mode(elevation::token().elevated, smoke) {
        elevation::show_error("点声 · 界面自检", error);
        std::process::exit(1);
    }
    // Started as administrator by hand: the interface reopens with the desktop's ordinary
    // token. With no such token (UAC turned off, no Explorer) it runs as before, elevated with
    // the user's own WebView2 profile, which the browser can write either way.
    if elevation::token().elevated {
        let launched = protected::source_root().map(|root| root.join("DotVoice.exe")).filter(|exe| exe.is_file())
            .and_then(|exe| elevation::start_medium(&exe, &[elevation::NO_ELEVATE.into()]).ok());
        if let Some(handle) = launched {
            unsafe { windows_sys::Win32::Foundation::CloseHandle(handle); }
            return;
        }
    }
    let mut context = tauri::generate_context!();
    if smoke {
        // A native check must not hand over to the user's live voice instance.
        context.config_mut().identifier.push_str(".smoke");
    }
    // Setup makes the windows itself, once the core client is there: Tauri would make them before,
    // and a page that asked it something meanwhile never got an answer (until 0.14.15). A smoke
    // run's have their WebView2 profile in its temp folder (smoke::create_windows).
    for window in &mut context.config_mut().app.windows {
        window.create = false;
    }
    if start_hidden() { ask_no_focus(context.config_mut()); }
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, args, _cwd| {
            if args.iter().any(|arg| arg == "--attach") { on_agent_attach(app); }
            else { on_second_start(app); }
        }))
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .manage(OverlayState::default())
        .manage(appearance::AppearanceState::default())
        .manage(StageState::default())
        .manage(rest::Views::default())
        .manage(Magnifier::default())
        .invoke_handler(tauri::generate_handler![
            core_call,
            core_ready,
            core_status,
            core_restart,
            overlay_show,
            overlay_hide,
            overlay_interactive,
            overlay_backdrop,
            overlay_reset_position,
            overlay_monitors,
            overlay_layout,
            overlay_snapshot,
            overlay_publish,
            overlay_action,
            stage_idle,
            view_drawn,
            show_main_window,
            hide_main_window,
            elevation_status,
            elevation_set,
            elevation_restart,
            elevation_refresh
        ])
        .setup(move |app| {
            let handle = app.handle().clone();
            stage::recover_cursor();
            let core = CoreClient::new(handle.clone(), smoke, on_core_event);
            app.manage(Arc::clone(&core));
            if smoke {
                smoke::create_windows(&handle)?;
                smoke::let_the_pages_ask_first();
            } else {
                for config in &app.config().app.windows {
                    tauri::WebviewWindowBuilder::from_config(&handle, config)?.build()?;
                }
            }
            for window in app.webview_windows().values() { rest::reload_after_crash(window); }
            shortcut::init(&handle, smoke);
            tray::build(&handle)?;
            if let Some(Ok(hwnd)) = app.get_webview_window("main").map(|window| window.hwnd()) {
                winstyle::drop_system_menu(hwnd.0 as _);
            }
            if let Some(window) = app.get_webview_window("overlay") {
                overlay::prepare(&window);
                overlay::place(&window, None, None);
            }
            if let Some(window) = app.get_webview_window("stage") {
                stage::prepare(&window);
            }
            overlay::start_hit_test(handle.clone());
            overlay::start_placement_watch(handle.clone());
            stage::start_cursor_stream(handle.clone());
            // A core that cannot start is reported (no page listens yet: again with every
            // retry, and to a page that asks) and retried on a schedule (B44).
            std::thread::spawn(move || {
                if core.start().is_ok() && start_hidden() {
                    core.notify("set_visible", json!({ "visible": false }));
                }
            });
            if smoke {
                smoke::run(handle.clone());
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            if window.label() != "main" {
                return;
            }
            // However it came to the front, a window in use is drawn. A hidden one is not in use: as it
            // is closed, the focus goes in and out of its web view a few times more (measured: 20 ms).
            if matches!(event, WindowEvent::Focused(true)) && window.is_visible().unwrap_or(true) {
                rest::wake(window.app_handle(), "main");
            }
            if let WindowEvent::CloseRequested { api, .. } = event {
                // Not managed yet while setup still builds the windows.
                let core = window.app_handle().try_state::<Arc<CoreClient>>();
                if !core.as_ref().is_some_and(|core| core.quitting.load(Ordering::SeqCst)) {
                    // Closing keeps DotVoice in the tray with the same armed state.
                    api.prevent_close();
                    let _ = window.hide();
                    rest::later(window.app_handle(), "main");
                    if let Some(core) = core {
                        core.notify("set_visible", json!({ "visible": false }));
                    }
                }
            }
        })
        .on_page_load(|webview, payload| {
            let finished = payload.event() == tauri::webview::PageLoadEvent::Finished;
            // Nobody sees these two yet: the presenting window waits for its mode, and after a
            // logon start the main one waits in the tray.
            if finished {
                match webview.label() {
                    "stage" => rest::later(webview.app_handle(), "stage"),
                    "main" if start_hidden() && !PAGE_SHOWN.load(Ordering::SeqCst) => rest::later(webview.app_handle(), "main"),
                    _ => {}
                }
            }
            if first_page_load(webview.label(), finished, start_hidden(), &PAGE_SHOWN) {
                if let Some(window) = webview.app_handle().get_webview_window("main") {
                    let _ = window.show();
                }
            }
        })
        .build(context);
    let app = match app {
        Ok(app) => app,
        Err(error) => {
            elevation::show_error("点声 · 界面启动失败", &error.to_string());
            std::process::exit(1);
        }
    };
    app.run(|app, event| {
        if let RunEvent::Exit = event {
            shortcut::exit(app);
            if let Some(lens) = app.try_state::<Magnifier>() {
                lens.stop();
            }
            if app.try_state::<StageState>().is_some() {
                stage::set_cursor_hidden(app, false);
            }
            // Whatever any thread did last, never leave a laser or blank pointer behind.
            stage::restore_system_cursor();
            if let Some(core) = app.try_state::<Arc<CoreClient>>() {
                core.shutdown(Duration::from_secs(3));
            }
        }
    });
}

#[cfg(test)]
mod tests {
    use super::{
        ask_no_focus, first_page_load, hotkey_problem, on_second_start, second_start, show_main, sync_hotkeys, SecondStart,
    };
    use serde_json::json;
    use std::cell::RefCell;
    use std::sync::atomic::AtomicBool;
    use std::sync::Mutex;

    #[test]
    fn a_voice_that_waits_for_a_pen_is_neither_an_error_nor_paused() {
        use super::shown_phase;
        assert_eq!(shown_phase(&json!({"phase":"disconnected","armed":true,"waiting":"pen"})), "waiting");
        assert_eq!(shown_phase(&json!({"phase":"disconnected","armed":false})), "disconnected");
        assert_eq!(shown_phase(&json!({"phase":"error"})), "error");
        assert_eq!(shown_phase(&json!({})), "disconnected");
    }

    #[test]
    fn old_components_offer_migration_without_promising_an_administrator_interface() {
        let text = super::elevation_offer_text(&json!({"source_version":"0.14.4","agent_capable":false}));
        assert_eq!(text, "管理员组件需要更新到 0.14.4 才能用于管理员窗口。现在更新吗？\n\n会出现一次 Windows 管理员确认。选择“否”时，点声以普通权限运行。");
    }

    #[test]
    fn a_declined_refresh_never_promises_the_old_components() {
        let text = super::elevation_offer_text(&json!({"source_version":"0.14.6","agent_capable":true}));
        assert!(text.starts_with("管理员组件可更新到版本 0.14.6。"));
        assert!(text.contains("选择“否”时，点声以普通权限运行"), "a version mismatch leaves only the local core");
        assert!(!text.contains("继续使用"));
    }

    #[test]
    fn an_interrupted_elevation_offer_does_not_consume_the_next_prompt() {
        let remembered = std::cell::Cell::new(false);
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            super::elevation_offer_accepted(|| panic!("shutdown while dialog is open"), || remembered.set(true))
        }));
        assert!(result.is_err());
        assert!(!remembered.get(), "opening a dialog is not a refusal");
    }

    #[test]
    fn only_an_explicit_no_is_remembered_before_maintenance_finishes() {
        use windows_sys::Win32::UI::WindowsAndMessaging::{IDNO, IDYES};
        for (answer, accepted, recorded) in [(0, false, false), (IDNO, false, true), (IDYES, true, false)] {
            let remembered = std::cell::Cell::new(false);
            assert_eq!(super::elevation_offer_accepted(|| answer, || remembered.set(true)), accepted);
            assert_eq!(remembered.get(), recorded, "dialog answer {answer}");
        }
    }

    #[test]
    fn refresh_uses_reported_task_state_and_requires_a_verified_source() {
        let mut copy = json!({"source_verified":true,"task":"ours","task_enabled":false,"agent_capable":false});
        assert_eq!(super::elevation_refresh_op(&copy), Ok(crate::elevation::TaskOp::Create));
        copy["agent_capable"] = json!(true);
        assert_eq!(super::elevation_refresh_op(&copy), Ok(crate::elevation::TaskOp::Refresh));
        copy["source_verified"] = json!(false);
        assert!(super::elevation_refresh_op(&copy).is_err());
    }

    #[test]
    fn a_hand_over_before_setup_managed_the_core_only_shows_the_window() {
        // The plugin calls back from its window procedure, where a panic aborts the process.
        let app = tauri::test::mock_app();
        on_second_start(app.handle());
        show_main(app.handle());
    }

    #[test]
    fn a_card_from_before_the_pages_listen_waits_for_both() {
        use super::{capsule_card, page_listens, Arc};
        use tauri::Listener;
        let app = tauri::test::mock_app();
        let told = Arc::new(Mutex::new(Vec::new()));
        let log = Arc::clone(&told);
        app.listen_any("core://event", move |event| log.lock().unwrap().push(event.payload().to_string()));
        capsule_card(app.handle(), "快捷键没有生效", "已被占用");
        page_listens(app.handle(), "stage");
        page_listens(app.handle(), "main");
        assert!(told.lock().unwrap().is_empty(), "the capsule would miss it");
        page_listens(app.handle(), "overlay");
        page_listens(app.handle(), "overlay");
        let told = told.lock().unwrap();
        assert_eq!(told.len(), 2, "one toast, one card, once");
        assert!(told[0].contains("notice") && told[1].contains("refusal") && told[1].contains("快捷键没有生效"));
    }

    #[test]
    fn a_start_while_quitting_is_relaunched_once_instead_of_swallowed() {
        let queued = AtomicBool::new(false);
        assert_eq!(second_start(None, &queued), SecondStart::Show, "the core is not managed yet");
        assert_eq!(second_start(Some(false), &queued), SecondStart::Show);
        assert_eq!(second_start(Some(true), &queued), SecondStart::Relaunch);
        assert_eq!(second_start(Some(true), &queued), SecondStart::Ignore, "one relauncher is enough");
        // A restart (兼容管理员权限窗口) already queued its own relauncher.
        assert_eq!(second_start(Some(true), &AtomicBool::new(true)), SecondStart::Ignore);
    }

    /// Registers through a fake OS: accelerators in `taken` fail; returns (unregistered, attempts, errors).
    fn sync(last: &Mutex<super::AppliedHotkeys>, prefs: &serde_json::Value, taken: &[&str]) -> (Vec<String>, Vec<String>, Vec<String>) {
        let unregistered = RefCell::new(Vec::new());
        let attempts = RefCell::new(Vec::new());
        let unregister = |accelerator: &str| unregistered.borrow_mut().push(accelerator.to_string());
        let errors = sync_hotkeys(last, prefs, unregister, |_name, accelerator| {
            attempts.borrow_mut().push(accelerator.to_string());
            if taken.contains(&accelerator) { Err("HotKey already registered".into()) } else { Ok(()) }
        });
        (unregistered.into_inner(), attempts.into_inner(), errors.into_iter().map(|(accelerator, _)| accelerator).collect())
    }

    #[test]
    fn an_unchanged_hotkey_map_is_not_registered_again() {
        let last = Mutex::new(None);
        let prefs = json!({ "hotkeys": { "toggle_mode": "Ctrl+Alt+M" }, "present": { "zoom": 2.0 } });
        assert_eq!(sync(&last, &prefs, &[]), (vec![], vec!["Ctrl+Alt+M".into()], vec![]), "the first map is applied");
        // A zoom step or another setting re-sends the same map: no re-register, no repeated notice.
        let zoomed = json!({ "hotkeys": { "toggle_mode": "Ctrl+Alt+M" }, "present": { "zoom": 2.5 } });
        assert_eq!(sync(&last, &zoomed, &[]), (vec![], vec![], vec![]));
        assert_eq!(
            sync(&last, &json!({ "hotkeys": { "toggle_mode": "Ctrl+Alt+N" } }), &[]),
            (vec!["Ctrl+Alt+M".into()], vec!["Ctrl+Alt+N".into()], vec![])
        );
        assert_eq!(sync(&last, &json!({ "hotkeys": {} }), &[]).0, ["Ctrl+Alt+N"], "clearing them applies too");
    }

    #[test]
    fn a_changed_hotkey_map_unregisters_only_what_registered_one_at_a_time() {
        // B43: never the plugin's unregister_all (it waits for the main thread holding its lock).
        let last = Mutex::new(None);
        let prefs = json!({ "hotkeys": { "toggle_mode": "Ctrl+Alt+M", "arm_toggle": "Ctrl+Alt+M", "quick_note": "Ctrl+Alt+N", "off": "" } });
        let (unregistered, _, errors) = sync(&last, &prefs, &[]);
        assert!(unregistered.is_empty(), "nothing was registered before");
        assert!(errors.is_empty());
        // Ctrl+Alt+M is held by toggle_mode now; arm_toggle's second claim on it fails.
        let last = Mutex::new(Some((prefs.get("hotkeys").cloned(), vec![("arm_toggle".to_string(), "Ctrl+Alt+M".to_string())])));
        let (mut unregistered, attempts, _) = sync(&last, &json!({ "hotkeys": { "toggle_mode": "Ctrl+Shift+M" } }), &[]);
        unregistered.sort();
        assert_eq!(unregistered, ["Ctrl+Alt+M", "Ctrl+Alt+N"], "each registered one once; not the failed claim, not the empty one");
        assert_eq!(attempts, ["Ctrl+Shift+M"]);
    }

    #[test]
    fn a_hotkey_that_was_taken_is_retried_silently_until_it_registers() {
        let last = Mutex::new(None);
        let prefs = json!({ "hotkeys": { "toggle_mode": "Ctrl+Alt+M", "quick_note": "Ctrl+Alt+N" } });
        let (_, _, errors) = sync(&last, &prefs, &["Ctrl+Alt+M"]);
        assert_eq!(errors, ["Ctrl+Alt+M"], "reported once");
        // Still held by the other program: retried, not reported again; the working one stays.
        assert_eq!(sync(&last, &prefs, &["Ctrl+Alt+M"]), (vec![], vec!["Ctrl+Alt+M".into()], vec![]));
        // The other program closed: the next 'prefs' (or re-saving the same key) registers it.
        assert_eq!(sync(&last, &prefs, &[]), (vec![], vec!["Ctrl+Alt+M".into()], vec![]));
        assert_eq!(sync(&last, &prefs, &[]), (vec![], vec![], vec![]), "nothing left to retry");
        // Registered after its retry: a later change unregisters it like the others.
        let (mut unregistered, _, _) = sync(&last, &json!({ "hotkeys": {} }), &[]);
        unregistered.sort();
        assert_eq!(unregistered, ["Ctrl+Alt+M", "Ctrl+Alt+N"]);
    }

    #[test]
    fn hotkey_notices_explain_the_problem_in_chinese() {
        assert_eq!(hotkey_problem("Ctrl+Alt+M"), "已被其他程序或另一项快捷键占用，请换一个组合");
        assert_eq!(hotkey_problem("Ctrl+Alt+Nope"), "按键组合无法识别");
        assert_eq!(hotkey_problem("Ctrl+Alt"), "按键组合无法识别");
    }

    #[test]
    fn the_main_window_is_shown_once_its_page_has_finished_loading() {
        let shown = AtomicBool::new(false);
        assert!(!first_page_load("main", false, false, &shown), "Started: nothing painted yet");
        assert!(!first_page_load("overlay", true, false, &shown));
        assert!(!first_page_load("main", true, true, &shown), "the logon task starts in the tray");
        assert!(first_page_load("main", true, false, &shown));
        assert!(!first_page_load("main", true, false, &shown), "a reload keeps the window where the user put it");
    }

    #[test]
    fn a_start_into_the_tray_asks_for_no_keyboard() {
        let mut config: tauri::Config = serde_json::from_str(include_str!("../tauri.conf.json")).unwrap();
        let asks = |config: &tauri::Config| config.app.windows.iter().filter(|w| w.focus).map(|w| w.label.clone()).collect::<Vec<_>>();
        assert_eq!(asks(&config), ["main"], "a start with its window open takes it, as always");
        ask_no_focus(&mut config);
        assert!(asks(&config).is_empty());
    }

    #[test]
    fn a_watch_that_stops_during_reenable_does_not_lose_the_new_watch() {
        use super::{begin_elevation_watch, end_elevation_watch, Ordering};
        let started = AtomicBool::new(true);
        assert!(!begin_elevation_watch(true, &started), "enable arrived while the old watcher was stopping");
        let restart = end_elevation_watch(&started, || {
            assert!(!started.load(Ordering::SeqCst), "release ownership before checking again");
            true
        });
        assert!(restart, "a concurrent reenable must be reconciled again");
        assert!(begin_elevation_watch(restart, &started));
        assert!(!begin_elevation_watch(true, &started));
    }

    #[test]
    fn unused_elevation_never_starts_its_watcher() {
        use super::{begin_elevation_watch, Ordering};
        let started = AtomicBool::new(false);
        assert!(!begin_elevation_watch(false, &started));
        assert!(!started.load(Ordering::SeqCst));
        assert!(begin_elevation_watch(true, &started), "enabling later starts monitoring");
        assert!(!begin_elevation_watch(true, &started), "only one watcher is created");
    }


}
