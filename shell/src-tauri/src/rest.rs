//! A window nobody can see rests (0.14.14).
//!
//! WebView2 goes on drawing for a window that is only hidden. In the tray the main window kept about
//! 200 MB of graphics memory and as much of the PC's, and drew every meter of a dictation, for a
//! picture nobody saw; the presenting window did the same outside its mode. Hidden for DELAY, a web
//! view is now invisible to the browser too and asked for little memory. Its page still runs and
//! hears every event; only the drawing stops.
//!
//! To the user nothing changes: before the main window shows again its view is awake and the page has
//! drawn what is true now, changes made meanwhile in their final look (lib/rest.ts answers with
//! `view_drawn` after a few frames), so it opens as complete as it always did. The pointer on the
//! tray icon wakes it ahead: a click there finds it ready.

use std::collections::HashMap;
use std::sync::{Condvar, Mutex};
use std::time::{Duration, Instant};
use tauri::{AppHandle, Manager, Runtime, WebviewWindow};
use webview2_com::Microsoft::Web::WebView2::Win32::{
    ICoreWebView2_19, COREWEBVIEW2_PROCESS_FAILED_KIND_RENDER_PROCESS_EXITED, COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_LOW, COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_NORMAL,
};
use webview2_com::ProcessFailedEventHandler;
use windows_core::Interface;

/// Closed and opened again within this, a window never rested: nothing is given back only to be
/// taken again, and what was moving when it closed comes to its end.
const DELAY: Duration = Duration::from_secs(10);
/// A page that does not answer (still loading, busy) never keeps its window closed.
const DRAWN_WITHIN: Duration = Duration::from_millis(400);

#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
enum Phase { #[default] Awake, Asleep, Waking }

/// `turn` counts hidings and needs: a rest asked for before the last of them is out of date.
/// `opening` counts what decides about a window that is being opened - an opening, a hiding. The
/// pointer on the tray icon is neither: it must not keep a window closed that was just asked for.
#[derive(Default)]
struct View { turn: u64, opening: u64, phase: Phase, kept: bool }

impl View {
    /// It is needed again: its phase until now.
    fn needed(&mut self) -> Phase {
        self.turn += 1;
        let before = self.phase;
        if before == Phase::Asleep { self.phase = Phase::Waking; }
        before
    }
}

#[derive(Default)]
pub struct Views { views: Mutex<HashMap<String, View>>, drawn: Condvar }

impl Views {
    /// Its window was hidden: one still being opened stays closed.
    fn closed(&self, label: &str) { self.views.lock().unwrap().entry(label.into()).or_default().opening += 1; }

    /// Nobody needs it now: the turn its rest belongs to; None while the view is kept awake.
    fn left(&self, label: &str) -> Option<u64> {
        let mut views = self.views.lock().unwrap();
        let view = views.entry(label.into()).or_default();
        if view.kept { return None; }
        view.turn += 1;
        Some(view.turn)
    }

    /// DELAY later: does it rest now? Not when anything happened since. (A view still `Waking` does:
    /// the presenting page draws when it is needed and never answers.)
    fn rests(&self, label: &str, turn: u64) -> bool {
        let mut views = self.views.lock().unwrap();
        let view = views.entry(label.into()).or_default();
        if view.kept || view.turn != turn || view.phase == Phase::Asleep { return false; }
        view.phase = Phase::Asleep;
        true
    }

    /// It is needed again: its phase until now.
    fn wake(&self, label: &str) -> Phase { self.views.lock().unwrap().entry(label.into()).or_default().needed() }

    /// Its window is asked for: the number of this opening, and the view's phase until now.
    fn opens(&self, label: &str) -> (u64, Phase) {
        let mut views = self.views.lock().unwrap();
        let view = views.entry(label.into()).or_default();
        view.opening += 1;
        (view.opening, view.needed())
    }

    fn keep(&self, label: &str, on: bool) {
        self.views.lock().unwrap().entry(label.into()).or_default().kept = on;
    }

    /// The page has drawn since it woke.
    pub fn drawn(&self, label: &str) {
        if let Some(view) = self.views.lock().unwrap().get_mut(label) {
            if view.phase == Phase::Waking { view.phase = Phase::Awake; }
        }
        self.drawn.notify_all();
    }

    /// Wait for that. False when the window was hidden or asked for again meanwhile: that is the
    /// one to follow then.
    fn wait(&self, label: &str, opening: u64, limit: Duration) -> bool {
        let views = self.views.lock().unwrap();
        let waking = |views: &mut HashMap<String, View>| views.get(label).is_some_and(|v| v.opening == opening && v.phase == Phase::Waking);
        let (mut views, _) = self.drawn.wait_timeout_while(views, limit, waking).unwrap();
        let view = views.entry(label.into()).or_default();
        if view.opening != opening { return false; }
        if view.phase == Phase::Waking { view.phase = Phase::Awake; }   // it never answered
        true
    }
}

/// The window was just hidden: its view rests in a while, unless it is needed before.
pub fn later<R: Runtime>(app: &AppHandle<R>, label: &'static str) {
    if let Some(views) = app.try_state::<Views>() { views.closed(label); }
    after(app, label, DELAY);
}

/// Its rest begins in `delay`, unless it is needed before or its window is open then.
pub fn after<R: Runtime>(app: &AppHandle<R>, label: &'static str, delay: Duration) {
    let Some(turn) = app.try_state::<Views>().and_then(|views| views.left(label)) else { return };
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        tokio::time::sleep(delay).await;
        let handle = app.clone();
        let _ = app.run_on_main_thread(move || {
            let hidden = handle.get_webview_window(label).and_then(|w| w.is_visible().ok()) == Some(false);
            if hidden && handle.state::<Views>().rests(label, turn) { set(&handle, label, false); }
        });
    });
}

/// Awake while `on` (the presenting window, all through its mode: a held key must draw at once).
pub fn keep<R: Runtime>(app: &AppHandle<R>, label: &'static str, on: bool) {
    let Some(views) = app.try_state::<Views>() else { return };
    views.keep(label, on);
    if on { wake(app, label); } else { later(app, label); }
}

/// The view is needed now; it draws from its next frame.
pub fn wake<R: Runtime>(app: &AppHandle<R>, label: &'static str) {
    if app.try_state::<Views>().is_some_and(|views| views.wake(label) == Phase::Asleep) { set(app, label, true); }
}

/// It may be wanted in a moment (the pointer is on the tray icon). If it is not, it rests again.
pub fn soon<R: Runtime>(app: &AppHandle<R>, label: &'static str) {
    wake(app, label);
    after(app, label, DELAY);
}

/// Run `open` (which shows the window, on the main thread) with the page drawn: at once when it did
/// not rest.
pub fn drawn_first<R: Runtime>(app: &AppHandle<R>, label: &'static str, open: impl FnOnce() + Send + 'static) {
    let Some(views) = app.try_state::<Views>() else { return open() };
    let (opening, before) = views.opens(label);
    if before == Phase::Awake { return open(); }
    if before == Phase::Asleep { set(app, label, true); }
    let app = app.clone();
    std::thread::spawn(move || {
        if app.state::<Views>().wait(label, opening, DRAWN_WITHIN) { let _ = app.run_on_main_thread(open); }
    });
}

/// Whether the browser draws this window's view, and how much memory it may keep for it.
fn set<R: Runtime>(app: &AppHandle<R>, label: &str, awake: bool) {
    let Some(window) = app.get_webview_window(label) else { return };
    let _ = window.with_webview(move |view| unsafe {
        let controller = view.controller();
        let level = |level| {
            // Runtimes before 114 have no such level; being invisible is most of it.
            if let Ok(core) = controller.CoreWebView2().and_then(|core| core.cast::<ICoreWebView2_19>()) {
                let _ = core.SetMemoryUsageTargetLevel(level);
            }
        };
        if awake {
            level(COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_NORMAL);
            let _ = controller.SetIsVisible(true);
        } else {
            let _ = controller.SetIsVisible(false);
            level(COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_LOW);
        }
    });
}

/// A page whose process ended (a crash, no memory left) stays blank until it is told to load again:
/// the capsule would be gone until DotVoice is restarted.
/// shortcut: a page that crashes again within 10 s stays blank, retry later if that is ever seen.
pub fn reload_after_crash<R: Runtime>(window: &WebviewWindow<R>) {
    let _ = window.with_webview(|view| unsafe {
        let Ok(core) = view.controller().CoreWebView2() else { return };
        let mut last: Option<Instant> = None;
        let handler = ProcessFailedEventHandler::create(Box::new(move |view, args| {
            let mut kind = Default::default();
            if let Some(args) = args { args.ProcessFailedKind(&mut kind)?; }
            if kind != COREWEBVIEW2_PROCESS_FAILED_KIND_RENDER_PROCESS_EXITED || last.is_some_and(|at| at.elapsed() < DELAY) { return Ok(()); }
            last = Some(Instant::now());
            view.map_or(Ok(()), |view| view.Reload())
        }));
        let _ = core.add_ProcessFailed(&handler, &mut Default::default());
    });
}

/// Does the browser draw this view? (the native check)
pub fn draws<R: Runtime>(app: &AppHandle<R>, label: &str) -> Option<bool> {
    let (send, receive) = std::sync::mpsc::channel();
    app.get_webview_window(label)?.with_webview(move |view| unsafe {
        let mut visible = Default::default();
        let _ = send.send(view.controller().IsVisible(&mut visible).ok().map(|()| visible.as_bool()));
    }).ok()?;
    receive.recv_timeout(Duration::from_secs(5)).ok().flatten()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;
    use std::time::Instant;

    const MAIN: &str = "main";

    #[test]
    fn a_view_rests_only_when_its_window_stayed_hidden() {
        let views = Views::default();
        let first = views.left(MAIN).unwrap();
        assert_eq!(views.opens(MAIN).1, Phase::Awake, "opened again before it rested: nothing to wait for");
        assert!(!views.rests(MAIN, first), "the earlier hiding no longer counts");
        let second = views.left(MAIN).unwrap();
        assert!(views.rests(MAIN, second));
        assert!(!views.rests(MAIN, second), "once");
        let (opening, before) = views.opens(MAIN);
        assert_eq!(before, Phase::Asleep, "this one wakes the web view");
        assert_eq!(views.opens(MAIN).1, Phase::Waking, "a second click waits for the same picture");
        assert!(!views.wait(MAIN, opening, Duration::from_secs(5)), "and it, not the first, opens the window");
    }

    #[test]
    fn the_window_opens_once_the_page_has_drawn_or_after_the_limit() {
        let views = Arc::new(Views::default());
        let rested = |views: &Views| { let turn = views.left(MAIN).unwrap(); assert!(views.rests(MAIN, turn)); views.opens(MAIN).0 };
        let opening = rested(&views);
        let page = Arc::clone(&views);
        let answer = std::thread::spawn(move || { std::thread::sleep(Duration::from_millis(30)); page.drawn("stage"); page.drawn(MAIN); });
        let started = Instant::now();
        assert!(views.wait(MAIN, opening, Duration::from_secs(20)));
        assert!(started.elapsed() >= Duration::from_millis(25) && started.elapsed() < Duration::from_secs(5), "{:?}", started.elapsed());
        answer.join().unwrap();
        assert_eq!(views.wake(MAIN), Phase::Awake);
        // A page that never answers: the limit, and awake all the same.
        let opening = rested(&views);
        assert!(views.wait(MAIN, opening, Duration::from_millis(20)));
        assert_eq!(views.wake(MAIN), Phase::Awake);
        // Closed again before it was drawn: it does not open behind the user's back.
        let opening = rested(&views);
        views.closed(MAIN);
        views.left(MAIN).unwrap();
        assert!(!views.wait(MAIN, opening, Duration::from_millis(20)));
    }

    #[test]
    fn the_pointer_on_the_tray_icon_leaves_an_opening_alone() {
        let views = Views::default();
        let turn = views.left(MAIN).unwrap();
        assert!(views.rests(MAIN, turn));
        let (opening, before) = views.opens(MAIN);   // "open" chosen in the tray's menu
        assert_eq!(before, Phase::Asleep);
        views.wake(MAIN);                            // and the pointer back over the icon (soon)
        views.left(MAIN);
        views.drawn(MAIN);
        assert!(views.wait(MAIN, opening, Duration::from_millis(20)), "the window still opens");
    }

    #[test]
    fn a_view_kept_awake_does_not_rest() {
        let views = Views::default();
        let before = views.left("stage").unwrap();
        views.keep("stage", true);
        assert_eq!(views.left("stage"), None);
        assert!(!views.rests("stage", before), "nor does a rest asked for before the mode began");
        views.keep("stage", false);
        for _ in 0..2 {
            let turn = views.left("stage").unwrap();
            assert!(views.rests("stage", turn));
            // Shown for a preview and hidden again: its page never answers, and it rests all the same.
            assert_eq!(views.wake("stage"), Phase::Asleep);
        }
    }

    #[test]
    fn without_a_browser_everything_opens_at_once() {
        let app = tauri::test::mock_app();
        let opened = Arc::new(Mutex::new(0));
        let count = Arc::clone(&opened);
        drawn_first(app.handle(), MAIN, move || *count.lock().unwrap() += 1);
        app.manage(Views::default());
        let count = Arc::clone(&opened);
        drawn_first(app.handle(), MAIN, move || *count.lock().unwrap() += 1);
        assert_eq!(*opened.lock().unwrap(), 2);
        wake(app.handle(), "stage");
        keep(app.handle(), "stage", true);
    }
}
