//! Keep helper windows (capsule, stage) out of the taskbar and Alt+Tab, and the native caption
//! buttons off the main window. tao recomputes both styles on every flag change, always adding
//! WS_EX_APPWINDOW and WS_SYSMENU, so they are corrected in WM_STYLECHANGING instead.

use windows_sys::Win32::Foundation::{HWND, LPARAM, LRESULT, WPARAM};
use windows_sys::Win32::UI::Shell::{DefSubclassProc, SetWindowSubclass};
use windows_sys::Win32::UI::WindowsAndMessaging::{
    GetWindowLongPtrW, SetWindowLongPtrW, SetWindowPos, GWL_EXSTYLE, GWL_STYLE, STYLESTRUCT, SWP_FRAMECHANGED,
    SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE, SWP_NOZORDER, WM_STYLECHANGING, WS_EX_APPWINDOW, WS_EX_TOOLWINDOW,
    WS_SYSMENU,
};

unsafe extern "system" fn tool_window_proc(
    hwnd: HWND,
    message: u32,
    wparam: WPARAM,
    lparam: LPARAM,
    _id: usize,
    _data: usize,
) -> LRESULT {
    if message == WM_STYLECHANGING && wparam as i32 == GWL_EXSTYLE {
        let style = &mut *(lparam as *mut STYLESTRUCT);
        style.styleNew = (style.styleNew & !WS_EX_APPWINDOW) | WS_EX_TOOLWINDOW;
    }
    DefSubclassProc(hwnd, message, wparam, lparam)
}

/// Must run on the thread that owns the window (the Tauri main thread).
pub fn make_tool_window(hwnd: HWND) {
    unsafe {
        SetWindowSubclass(hwnd, Some(tool_window_proc), 0x4456, 0);
        // Re-apply the current style once so the filter takes effect now.
        let style = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
        SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style);
    }
}

fn without_system_menu(style: u32) -> u32 {
    style & !WS_SYSMENU
}

unsafe extern "system" fn no_system_menu_proc(
    hwnd: HWND,
    message: u32,
    wparam: WPARAM,
    lparam: LPARAM,
    _id: usize,
    _data: usize,
) -> LRESULT {
    if message == WM_STYLECHANGING && wparam as i32 == GWL_STYLE {
        let style = &mut *(lparam as *mut STYLESTRUCT);
        style.styleNew = without_system_menu(style.styleNew);
    }
    DefSubclassProc(hwnd, message, wparam, lparam)
}

/// DWM draws the native caption buttons of a WS_SYSMENU window where its frame reaches into the
/// client area. Under the glass page they showed beside DotVoice's own when maximised, with Mica
/// and Acrylic alike. Without WS_SYSMENU the window has none, whatever the theme or the moment;
/// the taskbar still minimises and restores it. WS_CAPTION stays: without it a maximised window
/// covers the taskbar. Must run on the thread that owns the window. The page can show the window
/// before setup gets here, which does no harm: it is not maximised then, nor is the theme applied.
pub fn drop_system_menu(hwnd: HWND) {
    unsafe {
        SetWindowSubclass(hwnd, Some(no_system_menu_proc), 0x4457, 0);
        let style = GetWindowLongPtrW(hwnd, GWL_STYLE);
        SetWindowLongPtrW(hwnd, GWL_STYLE, style);
        SetWindowPos(hwnd, std::ptr::null_mut(), 0, 0, 0, 0, SWP_FRAMECHANGED | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE);
    }
}

#[cfg(test)]
mod tests {
    use super::without_system_menu;
    use windows_sys::Win32::UI::WindowsAndMessaging::{WS_CAPTION, WS_MAXIMIZEBOX, WS_MINIMIZEBOX, WS_SYSMENU, WS_THICKFRAME};

    #[test]
    fn the_main_window_loses_only_the_system_menu() {
        let tao = WS_CAPTION | WS_SYSMENU | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX;
        assert_eq!(without_system_menu(tao), WS_CAPTION | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX);
    }
}
