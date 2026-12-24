//! Notification-area icon: status, enable/pause, input/notes mode, quit.

use serde_json::json;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use tauri::menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, Runtime, Wry};

use crate::core_client::{CoreClient, Origin};
use crate::shortcut::Live;

const READY: &[u8] = include_bytes!("../icons/status-ready.ico");
const PAUSED: &[u8] = include_bytes!("../icons/status-paused.ico");
const ERROR: &[u8] = include_bytes!("../icons/status-error.ico");
const EXITED: &[u8] = include_bytes!("../icons/status-exited.ico");

/// The tray's (and the main window's) picture for a status light: green ready (recording
/// included), grey paused or unplugged, red when it should work and does not, white
/// (unlit) before the core first reports and while DotVoice quits.
fn icon(light: Live) -> &'static [u8] {
    match light {
        Live::Ready => READY,
        Live::Paused => PAUSED,
        Live::Error => ERROR,
        Live::Exited => EXITED,
    }
}

pub struct TrayHandles<R: Runtime = Wry> {
    open: MenuItem<R>,
    arm: MenuItem<R>,
    mode_input: CheckMenuItem<R>,
    mode_notes: CheckMenuItem<R>,
    last: Mutex<(String, bool)>,
    elevation_failed: AtomicBool,
}

impl<R: Runtime> TrayHandles<R> {
    /// The items that ask the core for something start disabled, until its first 'ready'.
    fn new(app: &AppHandle<R>) -> tauri::Result<Self> {
        Ok(Self {
            open: MenuItem::with_id(app, "open", "打开点声", true, None::<&str>)?,
            arm: MenuItem::with_id(app, "arm", "启用语音输入", false, None::<&str>)?,
            mode_input: CheckMenuItem::with_id(app, "mode_input", "输入到光标", false, true, None::<&str>)?,
            mode_notes: CheckMenuItem::with_id(app, "mode_notes", "留作笔记", false, false, None::<&str>)?,
            last: unreported(),
            elevation_failed: AtomicBool::new(false),
        })
    }

    /// While the core is down nothing would act on these, and muda would still flip a mode's
    /// check mark on click with no 'mode' event to put it back.
    fn set_core_available(&self, up: bool) {
        let _ = self.arm.set_enabled(up);
        let _ = self.mode_input.set_enabled(up);
        let _ = self.mode_notes.set_enabled(up);
    }
}

pub fn set_core_available(app: &AppHandle, up: bool) {
    if let Some(handles) = app.try_state::<TrayHandles>() {
        handles.set_core_available(up);
    }
}

/// Keep a failed administrator-core connection visible while the window is in the tray.
pub fn set_elevation_failed(app: &AppHandle, failed: bool) {
    let Some(handles) = app.try_state::<TrayHandles>() else { return };
    if handles.elevation_failed.swap(failed, Ordering::SeqCst) == failed { return; }
    if let Some(tray) = app.tray_by_id("main") {
        if let Ok(last) = handles.last.lock() {
            let _ = tray.set_tooltip(Some(tooltip(&last.0, failed)));
        }
    }
}

fn tooltip(phase: &str, elevation_failed: bool) -> String {
    let status = if phase.is_empty() { "点声 DotVoice · 正在启动".to_string() } else { format!("点声 · {}", phase_label(phase)) };
    let notice = if elevation_failed { "（管理员核心未连接）" } else { "" };
    format!("{status}{notice} · 双击打开")
}

/// The tray's words for a phase. "core_down" is the shell's own: no core runs (it exited
/// for good, is being restarted, or could not be started); "quitting" while DotVoice quits.
pub fn phase_label(phase: &str) -> &'static str {
    match phase {
        "idle" => "已就绪",
        "starting" => "正在接入",
        "recording" => "正在听",
        "processing" => "识别中",
        "error" => "连接异常",
        "waiting" => "等待插入翻页笔",
        "core_down" => "核心未运行",
        "quitting" => "正在退出",
        _ => "已暂停",
    }
}

pub fn build(app: &AppHandle) -> tauri::Result<()> {
    let handles = TrayHandles::new(app)?;
    let quit = MenuItem::with_id(app, "quit", "退出点声", true, None::<&str>)?;
    let menu = Menu::with_items(
        app,
        &[
            &handles.open,
            &handles.arm,
            &PredefinedMenuItem::separator(app)?,
            &handles.mode_input,
            &handles.mode_notes,
            &PredefinedMenuItem::separator(app)?,
            &quit,
        ],
    )?;
    TrayIconBuilder::with_id("main")
        // Unlit until the core first reports.
        .icon(crate::shortcut::small_icon(icon(Live::Exited))?)
        .tooltip(tooltip("", false))
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| {
            let core = app.state::<Arc<CoreClient>>();
            // Requests with an id: a refusal (say, while a device switch runs) shows on the capsule.
            match event.id().as_ref() {
                "open" => crate::show_main(app),
                "arm" => {
                    let armed = app
                        .state::<TrayHandles>()
                        .last
                        .lock()
                        .map(|l| l.1)
                        .unwrap_or(false);
                    core.request(Origin::Tray, "action", json!({ "action": if armed { "disarm" } else { "arm" } }));
                }
                "mode_input" => {
                    core.request(Origin::Tray, "set_mode", json!({ "value": "input", "source": "tray" }));
                }
                "mode_notes" => {
                    core.request(Origin::Tray, "set_mode", json!({ "value": "notes", "source": "tray" }));
                }
                "quit" => crate::quit(app),
                _ => {}
            }
        })
        .on_tray_icon_event(|tray, event| match event {
            TrayIconEvent::Enter { .. } => crate::rest::soon(tray.app_handle(), "main"),
            TrayIconEvent::DoubleClick { button: MouseButton::Left, .. } => crate::show_main(tray.app_handle()),
            TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, .. } => {}
            _ => {}
        })
        .build(app)?;
    app.manage(handles);
    Ok(())
}

/// Nothing reported yet. No real phase matches it, so the first report is always applied
/// (a core's first one, ("disconnected", false), included).
fn unreported() -> Mutex<(String, bool)> {
    Mutex::new((String::new(), false))
}

/// Remember this report; false when it repeats the last one.
fn record(last: &Mutex<(String, bool)>, phase: &str, armed: bool) -> bool {
    let mut last = last.lock().unwrap();
    if last.0 == phase && last.1 == armed {
        return false;
    }
    *last = (phase.to_string(), armed);
    true
}

/// While quitting the tray already says so: the core's last reports on its way out (paused,
/// then gone) must not light it again.
fn quitting(app: &AppHandle) -> bool {
    app.try_state::<Arc<CoreClient>>().is_some_and(|core| core.quitting.load(Ordering::SeqCst))
}

pub fn update_phase(app: &AppHandle, phase: &str, armed: bool) {
    if quitting(app) {
        return;
    }
    // Every report, even an unchanged one: the shortcut worker de-duplicates itself.
    crate::shortcut::update_phase(app, phase);
    show(app, phase, armed, Live::from_phase(phase));
}

/// DotVoice is quitting (its core may take a while to let go): the unlit "not running" dot,
/// as the live shortcuts show at once.
pub fn quitting_now(app: &AppHandle) {
    show(app, "quitting", false, Live::Exited);
}

fn show(app: &AppHandle, phase: &str, armed: bool, light: Live) {
    let Some(handles) = app.try_state::<TrayHandles>() else { return };
    if !record(&handles.last, phase, armed) {
        return;
    }
    let label = phase_label(phase);
    if let Some(tray) = app.tray_by_id("main") {
        if let Ok(image) = crate::shortcut::small_icon(icon(light)) {
            let _ = tray.set_icon(Some(image));
        }
        let _ = tray.set_tooltip(Some(tooltip(phase, handles.elevation_failed.load(Ordering::SeqCst))));
    }
    let _ = handles.open.set_text(format!("打开点声 · {label}"));
    let _ = handles.arm.set_text(if armed { "暂停语音输入" } else { "启用语音输入" });
    // One light only: the dot of the d itself. No taskbar overlay badge on top of it
    // (an overlay plus a lit pin showed two dots); the window icon carries the state.
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.set_overlay_icon(None);
        if let Ok(image) = crate::shortcut::big_icon(icon(light)) {
            let _ = window.set_icon(image);
        }
    }
}

pub fn update_mode(app: &AppHandle, value: &str) {
    if let Some(handles) = app.try_state::<TrayHandles>() {
        let _ = handles.mode_input.set_checked(value == "input");
        let _ = handles.mode_notes.set_checked(value == "notes");
    }
}

#[cfg(test)]
mod tests {
    use super::{icon, phase_label, record, tooltip, unreported, TrayHandles};
    use crate::shortcut::tests::{led, tone};
    use crate::shortcut::Live;

    #[test]
    fn the_tray_light_is_green_while_recording_grey_when_paused_and_red_only_for_errors() {
        let light = |phase: &str| tone(led(icon(Live::from_phase(phase))));
        for phase in ["idle", "starting", "recording", "processing"] {
            assert_eq!(light(phase), "green", "{phase}");
        }
        assert_eq!(light("disconnected"), "grey", "paused was red before 0.12");
        assert_eq!(light("waiting"), "grey", "no pen plugged in is no error");
        assert_eq!(phase_label("waiting"), "等待插入翻页笔");
        assert_eq!(light("error"), "red");
        assert_eq!(light("core_down"), "red", "the core exited or could not start");
        assert_eq!(tone(led(icon(Live::Exited))), "white", "before the first report, and while quitting");
        assert_eq!(phase_label("recording"), "正在听");
        assert_eq!(phase_label("core_down"), "核心未运行");
        assert_eq!(phase_label("disconnected"), "已暂停");
    }

    #[test]
    fn core_actions_are_disabled_until_ready_and_again_after_the_core_exits() {
        let app = tauri::test::mock_app();
        let handles = TrayHandles::new(app.handle()).unwrap();
        let enabled = |h: &TrayHandles<_>| {
            [h.arm.is_enabled(), h.mode_input.is_enabled(), h.mode_notes.is_enabled()].map(|e| e.unwrap())
        };
        assert_eq!(enabled(&handles), [false; 3], "no core yet");
        assert!(handles.open.is_enabled().unwrap(), "the window opens without a core");
        handles.set_core_available(true);
        assert_eq!(enabled(&handles), [true; 3]);
        handles.set_core_available(false);
        assert_eq!(enabled(&handles), [false; 3], "core_exit: no silent clicks, no stray check marks");
    }

    #[test]
    fn the_first_report_is_applied_even_when_it_is_disconnected_and_paused() {
        let last = unreported();
        assert!(record(&last, "disconnected", false), "the core's first report sets icon and tooltip");
        assert!(!record(&last, "disconnected", false));
        assert!(record(&last, "disconnected", true));
        assert!(record(&last, "error", true));
        assert!(!record(&last, "error", true));
    }

    #[test]
    fn an_unavailable_admin_core_stays_visible_in_every_tray_phase() {
        assert_eq!(tooltip("", false), "点声 DotVoice · 正在启动 · 双击打开");
        assert_eq!(tooltip("idle", false), "点声 · 已就绪 · 双击打开");
        for phase in ["", "starting", "idle", "recording", "processing", "error", "core_down", "disconnected", "quitting"] {
            let text = tooltip(phase, true);
            assert!(text.contains("（管理员核心未连接）"), "{phase}");
            assert!(text.ends_with(" · 双击打开"), "{phase}");
        }
    }
}
