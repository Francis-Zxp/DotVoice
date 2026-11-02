//! Match the native backdrop to the selected page palette. Only main uses
//! Acrylic; the capsule keeps its own independently rendered material.
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use serde_json::Value;
use tauri::{window::{Color, Effect, EffectsBuilder}, AppHandle, Manager, Theme};
use windows_sys::Win32::Foundation::{HWND, LPARAM, LRESULT, WPARAM};
use windows_sys::Win32::Graphics::Dwm::{DwmExtendFrameIntoClientArea, DwmSetWindowAttribute, DWMWA_USE_IMMERSIVE_DARK_MODE};
use windows_sys::Win32::UI::Controls::MARGINS;
use windows_sys::Win32::UI::Shell::{DefSubclassProc, SetWindowSubclass};
use windows_sys::Win32::UI::WindowsAndMessaging::{GetForegroundWindow, SendMessageW, WM_NCACTIVATE};

/// Windows 11 swaps Acrylic for a flat fallback colour while a window is inactive, so the glass
/// page showed one background after a click inside it and another after a click elsewhere. With a
/// glass theme the main window's frame stays in its active state (WM_NCACTIVATE always TRUE), which
/// keeps the Acrylic; nothing in DotVoice reads the main window's focus events.
static KEEP_BACKDROP: AtomicBool = AtomicBool::new(false);
const KEEP_BACKDROP_ID: usize = 0x6476_6763;

fn ncactivate_wparam(msg: u32, wparam: WPARAM, keep: bool) -> WPARAM {
    if msg == WM_NCACTIVATE && keep { 1 } else { wparam }
}

unsafe extern "system" fn keep_backdrop(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM, _id: usize, _data: usize) -> LRESULT {
    DefSubclassProc(hwnd, msg, ncactivate_wparam(msg, wparam, KEEP_BACKDROP.load(Ordering::Relaxed)), lparam)
}

/// Main thread only (the window's own). Re-sends WM_NCACTIVATE so a change applies at once:
/// kept active with glass, the true foreground state otherwise.
unsafe fn keep_backdrop_active(hwnd: HWND, glass: bool) {
    KEEP_BACKDROP.store(glass, Ordering::Relaxed);
    SetWindowSubclass(hwnd, Some(keep_backdrop), KEEP_BACKDROP_ID, 0);
    SendMessageW(hwnd, WM_NCACTIVATE, usize::from(GetForegroundWindow() == hwnd), 0);
}

#[derive(Default)]
pub struct AppearanceState(Mutex<Option<String>>);

pub fn apply(app: &AppHandle, prefs: &Value) {
    let theme = prefs["appearance"]["theme"].as_str().unwrap_or("system").to_string();
    let handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        let state = handle.state::<AppearanceState>();
        let mut previous = state.0.lock().unwrap();
        if previous.as_deref() == Some(theme.as_str()) { return }
        let Some(window) = handle.get_webview_window("main") else { return };
        let native_theme = match theme.as_str() {
            "dark" | "glass" => Some(Theme::Dark),
            "light" | "glass-light" => Some(Theme::Light),
            _ => None,
        };
        let result = window.set_theme(native_theme).and_then(|_| {
            window.set_background_color(Some(Color(0, 0, 0, 0)))?;
            // The frameless shadow has a one-pixel glass frame by default.
            // Extend it through the client area so the backdrop can show there.
            if let Ok(hwnd) = window.hwnd() {
                let glass = theme == "glass" || theme == "glass-light";
                let margin = if glass { -1 } else { 1 };
                let margins = MARGINS { cxLeftWidth: margin, cxRightWidth: margin, cyTopHeight: margin, cyBottomHeight: margin };
                unsafe {
                    if let Some(dark) = immersive_dark(native_theme) {
                        DwmSetWindowAttribute(hwnd.0 as _, DWMWA_USE_IMMERSIVE_DARK_MODE as u32, &dark as *const _ as _, 4);
                    }
                    DwmExtendFrameIntoClientArea(hwnd.0 as _, &margins);
                    keep_backdrop_active(hwnd.0 as _, glass);
                }
            }
            // Both liquid-glass themes sit on Acrylic; its tint follows the window's light/dark theme.
            window.set_effects(if theme == "glass" || theme == "glass-light" {
                Some(EffectsBuilder::new().effect(glass_effect()).build())
            } else { None })
        });
        if result.is_ok() { *previous = Some(theme); }
    });
}

/// Acrylic, on Windows 11 too. It was chosen over Mica for the native caption buttons seen when
/// maximised (0.13), but both showed them; winstyle::drop_system_menu is what removes them.
fn glass_effect() -> Effect {
    Effect::Acrylic
}

/// The DWMWA_SYSTEMBACKDROP_TYPE the glass theme leaves on a window (the native smoke reads it):
/// Acrylic is DWMSBT_TRANSIENTWINDOW (3).
pub fn glass_backdrop_type() -> u32 {
    3
}

/// The DWM dark frame for an explicit theme. "system" leaves it to tao, which follows the
/// Windows setting (writing light here would put a light frame round a dark page).
fn immersive_dark(native_theme: Option<Theme>) -> Option<i32> {
    native_theme.map(|theme| i32::from(theme == Theme::Dark))
}

#[cfg(test)]
mod tests {
    use super::{glass_effect, immersive_dark, ncactivate_wparam};
    use tauri::{window::Effect, Theme};
    use windows_sys::Win32::UI::WindowsAndMessaging::{WM_ACTIVATE, WM_NCACTIVATE};

    #[test]
    fn glass_keeps_the_frame_active_so_acrylic_never_turns_flat() {
        assert_eq!(ncactivate_wparam(WM_NCACTIVATE, 0, true), 1);
        assert_eq!(ncactivate_wparam(WM_NCACTIVATE, 0, false), 0, "other themes keep the real state");
        assert_eq!(ncactivate_wparam(WM_NCACTIVATE, 1, false), 1);
        assert_eq!(ncactivate_wparam(WM_ACTIVATE, 0, true), 0, "only the frame state is kept");
    }

    #[test]
    fn glass_stays_on_acrylic_where_mica_showed_the_native_caption_buttons() {
        assert!(matches!(glass_effect(), Effect::Acrylic));
        assert_eq!(super::glass_backdrop_type(), 3);
    }

    #[test]
    fn the_system_theme_leaves_the_dark_frame_to_windows() {
        assert_eq!(immersive_dark(None), None);
        assert_eq!(immersive_dark(Some(Theme::Dark)), Some(1));
        assert_eq!(immersive_dark(Some(Theme::Light)), Some(0));
    }
}
