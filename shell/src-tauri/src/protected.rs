//! The protected administrator copy and its consent/status boundary.

use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::io::Write;
use std::os::windows::process::CommandExt;
use std::os::windows::fs::MetadataExt;
use std::process::{Command, Stdio};
use std::ptr::null_mut;
use windows_sys::Win32::System::Com::CoTaskMemFree;
use windows_sys::Win32::System::LibraryLoader::{SetDefaultDllDirectories, SetDllDirectoryW, LOAD_LIBRARY_SEARCH_DEFAULT_DIRS};
use windows_sys::Win32::UI::Shell::{SHGetKnownFolderPath, FOLDERID_LocalAppData, FOLDERID_ProgramFiles};

pub fn uses_project_core(debug: bool, elevated: bool) -> bool { debug && !elevated }

pub fn runtime_mode(elevated: bool, smoke: bool) -> Result<(), &'static str> {
    if elevated && smoke { Err("界面自检请从普通权限的点声副本运行，以免创建不受保护的管理员缓存。") } else { Ok(()) }
}

pub fn protection(copy: &Value) -> &'static str {
    if copy["legacy_task"] == true { "legacy" }
    else if copy["protected_task"] == true && copy["task_ours"] != true { "mismatch" }
    else if copy["pin_ok"] == true && (copy["agent_capable"] != true || copy["agent_protocol"] != 1) { "legacy" }
    else if copy["pin_ok"] == true && copy["refresh_available"] == true { "stale" }
    else if copy["pin_ok"] == true { "current" }
    else if copy["protected_version"].is_string() { "mismatch" }
    else if copy["task_exists"] == true { "missing" }
    else { "none" }
}

fn known_folder(id: &windows_sys::core::GUID) -> Option<PathBuf> {
    unsafe {
        let mut raw = null_mut();
        if SHGetKnownFolderPath(id, 0, null_mut(), &mut raw) < 0 || raw.is_null() { return None; }
        let len = (0..).take_while(|&i| *raw.add(i) != 0).count();
        let folder = PathBuf::from(String::from_utf16_lossy(std::slice::from_raw_parts(raw, len)));
        CoTaskMemFree(raw as *const _);
        Some(folder)
    }
}

pub fn user_data() -> Option<PathBuf> { known_folder(&FOLDERID_LocalAppData).map(|p| p.join("DotVoice")) }
pub fn source_root() -> Option<PathBuf> { known_folder(&FOLDERID_LocalAppData).map(|p| p.join("Programs").join("DotVoice")) }
pub fn root() -> Option<PathBuf> { known_folder(&FOLDERID_ProgramFiles).map(|p| p.join("DotVoice")) }

pub fn source_revision() -> Option<(std::time::SystemTime, u64, std::time::SystemTime, u64)> {
    let root = source_root()?;
    installation_revision(&root)
}

pub fn launch_status(smoke: bool, used: impl FnOnce() -> bool, check: impl FnOnce() -> Value) -> Value {
    if smoke || !used() { json!({}) } else { check() }
}

pub fn in_use(enabled: bool) -> bool {
    crate::elevation::token().elevated || enabled || root().is_some_and(|root| root.exists()) || crate::elevation::task_exists()
}

fn installation_revision(root: &Path) -> Option<(std::time::SystemTime, u64, std::time::SystemTime, u64)> {
    let info = std::fs::metadata(root.join("installed.json")).ok()?;
    let manifest = std::fs::metadata(root.join("installed-files.json")).ok()?;
    Some((info.modified().ok()?, info.len(), manifest.modified().ok()?, manifest.len()))
}

pub fn is_protected_exe(exe: &Path) -> bool {
    root().is_some_and(|p| crate::elevation::same_path(&exe.to_string_lossy(), &p.join("DotVoice.exe")))
}

pub fn assert_no_reparse(path: &Path, allow_missing_leaf: bool) -> Result<(), String> {
    for (index, ancestor) in path.ancestors().enumerate() {
        match std::fs::symlink_metadata(ancestor) {
            Ok(metadata) if metadata.file_attributes() & 0x400 != 0 => return Err("管理员副本不能使用符号链接或目录联接。".into()),
            Ok(_) => {},
            Err(error) if index == 0 && allow_missing_leaf && error.kind() == std::io::ErrorKind::NotFound => {},
            Err(error) => return Err(format!("无法检查管理员组件路径：{error}")),
        }
    }
    Ok(())
}

fn matching_ui_failure(marker: Option<Value>, version: &str) -> Option<Value> {
    marker.filter(|marker| marker["version"].as_str() == Some(version))
}

/// The old marker is read only to explain migration; it never controls agent health.
fn add_legacy_ui_status(copy: &mut Value) {
    let version = copy["protected_version"].as_str().unwrap_or_default();
    let marker = matching_ui_failure(copy["ui_failure"].as_object().map(|_| copy["ui_failure"].clone()), version);
    copy["legacy_ui_failure"] = json!(marker.is_some() || copy["ui_failure_invalid"] == true);
}

/// Validate the image used by the administrator agent, not a caller-selected executable.
/// Verify checks every pinned file (or its protected cache) and the full ACL tree.
pub fn verify_agent_exe(exe: &Path, sid: &str) -> Result<Value, String> {
    let root = root().ok_or("无法读取管理员组件目录")?;
    if !is_protected_exe(exe) { return Err("管理员代理必须从受保护副本启动。".into()); }
    for path in [exe.to_path_buf(), root.join("core").join("dotvoice-core.exe"), root.join("Temp"), root.join("agent.json"), root.join("pinned.json")] {
        assert_no_reparse(&path, false)?;
    }
    let copy = run_script("Verify", sid)?;
    validate_agent_copy(&copy, &root)?;
    Ok(copy)
}

/// The agent's start: the last full Verify while the tree is unchanged since (see verified.rs),
/// otherwise a full Verify, recorded for the next start.
pub fn verify_agent_start(exe: &Path, sid: &str) -> Result<Value, String> {
    let root = root().ok_or("无法读取管理员组件目录")?;
    if is_protected_exe(exe) && assert_no_reparse(exe, false).is_ok() {
        if let Some(copy) = crate::verified::cached_copy(&root) { return Ok(copy); }
    }
    let before = crate::verified::tree_fingerprint(&root);
    let copy = verify_agent_exe(exe, sid)?;
    crate::verified::record(&root, before, &copy);
    Ok(copy)
}

pub(crate) fn validate_agent_copy(copy: &Value, root: &Path) -> Result<(), String> {
    if !copy.is_object() || copy["pin_ok"] != true || copy["agent_capable"] != true || copy["agent_protocol"] != 1
        || copy["task_ours"] != true || copy["task_secure"] != true
        || !copy["error"].is_null()
        || !copy["protected_root"].as_str().is_some_and(|path| crate::elevation::same_path(path, &root)) {
        return Err("管理员组件校验失败，请重新加固。".into());
    }
    Ok(())
}

/// Reuse the UI's Quick result: the same protected image, no reparse point on its path,
/// and a trusted agent marker and task. The agent does full verification before serving.
pub fn verify_agent_image(exe: &Path, copy: &Value) -> Result<(), String> {
    let root = root().ok_or("无法读取管理员组件目录")?;
    if !is_protected_exe(exe) { return Err("管理员代理必须从受保护副本启动。".into()); }
    assert_no_reparse(exe, false)?;
    if !task_can_start(copy) || !copy["protected_root"].as_str().is_some_and(|path| crate::elevation::same_path(path, &root)) {
        return Err("管理员组件校验失败，请重新加固。".into());
    }
    Ok(())
}

fn ps_literal(text: &str) -> String { format!("'{}'", text.replace('\'', "''")) }

/// The maintenance helper as embedded. The .ps1 keeps its UTF-8 BOM for Windows PowerShell's own
/// -File runs; embedded mid-script, U+FEFF glued onto its first `function` keyword and every
/// Status / Enable / Refresh / Remove failed before it started (0.13.0).
fn helper_source() -> &'static str {
    include_str!("../../../installer/protected-copy.ps1").trim_start_matches('\u{feff}')
}

pub fn script(action: &str, sid: &str) -> Result<String, String> {
    if !matches!(action, "Status" | "Quick" | "Verify" | "Enable" | "Refresh" | "Remove") { return Err("无效的管理员操作".into()); }
    let source = if matches!(action, "Quick" | "Verify") { String::new() } else {
        format!(" -SourceRoot {}", ps_literal(&source_root().ok_or("无法读取 Windows 安装目录")?.to_string_lossy()))
    };
    Ok(format!("$ErrorActionPreference='Stop'\n[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)\n{}\ntry {{ Invoke-DotVoiceProtectedCopy -Action {}{} -UserSid {} }} catch {{ [Console]::Error.WriteLine($_.Exception.Message); exit 1 }}\n", helper_source(), action, source, ps_literal(sid)))
}

fn base64(bytes: &[u8]) -> String {
    const TABLE: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut result = String::with_capacity(bytes.len().div_ceil(3) * 4);
    for block in bytes.chunks(3) {
        let word = (u32::from(block[0]) << 16) | (u32::from(*block.get(1).unwrap_or(&0)) << 8) | u32::from(*block.get(2).unwrap_or(&0));
        for shift in [18, 12] { result.push(TABLE[((word >> shift) & 63) as usize] as char); }
        result.push(if block.len() > 1 { TABLE[((word >> 6) & 63) as usize] as char } else { '=' });
        result.push(if block.len() > 2 { TABLE[(word & 63) as usize] as char } else { '=' });
    }
    result
}

pub fn run_script(action: &str, sid: &str) -> Result<Value, String> {
    run_powershell(&script(action, sid)?)
}

fn run_powershell(input: &str) -> Result<Value, String> {
    let mut command = Command::new(crate::elevation::windows_folder(true).join("WindowsPowerShell").join("v1.0").join("powershell.exe"));
    command.args(["-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", "& ([scriptblock]::Create([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String([Console]::In.ReadToEnd()))))"])
        .current_dir(crate::elevation::windows_folder(true)).creation_flags(0x0800_0000)
        .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped());
    sanitize_command(&mut command);
    let mut child = command.spawn().map_err(|e| format!("无法检查管理员副本：{e}"))?;
    child.stdin.take().ok_or("无法连接管理员操作")?.write_all(base64(input.as_bytes()).as_bytes()).map_err(|e| e.to_string())?;
    let output = child.wait_with_output().map_err(|e| e.to_string())?;
    if !output.status.success() {
        return Err(format!("管理员副本操作失败：{}", String::from_utf8_lossy(&output.stderr).trim()));
    }
    let text = String::from_utf8_lossy(&output.stdout);
    serde_json::from_str(text.trim_start_matches('\u{feff}').trim()).map_err(|_| "无法读取管理员副本状态".into())
}

fn status_fields(mut copy: Value) -> Value {
    copy["protection"] = json!(protection(&copy));
    copy["task"] = json!(if copy["task_ours"] == true || copy["protected_task"] == true || copy["legacy_task"] == true { "ours" } else if copy["task_exists"] == true { "other" } else { "missing" });
    copy["pin"] = json!(if copy["pin_ok"] == true { "ok" } else if copy["protected_version"].is_string() { "mismatch" } else { "missing" });
    copy
}

/// Missing and pre-agent copies cannot run our headless task. Avoid even PowerShell startup;
/// an unchanged tree reuses the agent's last full verification.
pub fn quick_status() -> Value {
    quick_status_with(root().as_deref(), || match root().as_deref().and_then(crate::verified::cached_copy) {
        Some(mut copy) => { copy["quick"] = json!(true); Ok(copy) }
        None => run_script("Quick", ""),
    })
}

fn quick_status_with(root: Option<&Path>, check: impl FnOnce() -> Result<Value, String>) -> Value {
    if !root.is_some_and(|root| root.is_dir() && root.join("agent.json").is_file()) {
        return json!({"quick":true,"task":"missing","pin":"missing","protection":"none","pin_ok":false,"agent_capable":false,"agent_protocol":null});
    }
    match check() {
        Ok(copy) if copy.is_object() => status_fields(copy),
        Ok(_) => json!({"quick":true,"task":"missing","protection":"mismatch","pin":"mismatch","error":"管理员副本状态格式无效"}),
        Err(error) => json!({"quick":true,"task":"missing","protection":"mismatch","pin":"mismatch","pin_ok":false,"agent_capable":false,"error":error}),
    }
}

pub fn copy_status() -> Value {
    match run_script("Status", "") {
        Ok(mut copy) => {
            if !copy.is_object() { return json!({"protection":"mismatch","pin":"mismatch","error":"管理员副本状态格式无效"}); }
            add_legacy_ui_status(&mut copy);
            copy = status_fields(copy);
            let (declined, pending) = offer_flags(&copy, offered().as_deref());
            copy["refresh_declined"] = json!(declined);
            copy["offer_pending"] = json!(pending);
            copy
        }
        Err(error) => json!({"task":"missing","protection":"mismatch","pin":"mismatch","pin_ok":false,"refresh_available":false,"source_verified":false,"agent_protocol":null,"agent_capable":false,"task_enabled":false,"error":error}),
    }
}

pub fn offer_key(copy: &Value) -> Option<String> {
    if copy["source_verified"] != true { return None; }
    let migrate = copy["legacy_task"] == true || (copy["protected_version"].is_string() && (copy["agent_capable"] != true || copy["agent_protocol"] != 1));
    if !migrate && copy["refresh_available"] != true { return None; }
    let version = copy["source_version"].as_str()?;
    Some(format!("{}:{version}", if migrate { "agent" } else { "refresh" }))
}

fn offer_flags(copy: &Value, previous: Option<&str>) -> (bool, bool) {
    let key = offer_key(copy);
    let declined = key.as_deref().is_some_and(|key| previous == Some(key));
    (declined, key.is_some() && !declined)
}

/// Never run an older task speculatively: it could create an administrator WebView.
pub fn task_can_start(copy: &Value) -> bool {
    copy.is_object() && copy["task_exists"] == true && copy["task_ours"] == true
        && copy["task_secure"] == true && copy["task_enabled"] == true && copy["pin_ok"] == true
        && copy["agent_capable"] == true && copy["agent_protocol"] == 1
        && copy["legacy_task"] != true && copy["error"].is_null()
}

fn offered() -> Option<String> {
    offer_history()["offered"].as_str().map(str::to_string)
}

fn offer_history() -> Value {
    user_data().and_then(|data|std::fs::read_to_string(data.join("runtime").join("elevation-offer.json")).ok())
        .and_then(|text|serde_json::from_str::<Value>(&text).ok()).filter(Value::is_object).unwrap_or_else(||json!({}))
}

fn save_history(history: &Value) {
    if let Some(data) = user_data() {
        let folder = data.join("runtime");
        let _ = std::fs::create_dir_all(&folder);
        let _ = std::fs::write(folder.join("elevation-offer.json"), history.to_string());
    }
}

pub fn remember_offer(copy: &Value) {
    if let Some(key) = offer_key(copy) {
        let mut history = offer_history();
        history["offered"] = json!(key);
        save_history(&history);
    }
}

/// A "是" that failed is no answer: the next start offers the same version again.
pub fn forget_offer() {
    let mut history = offer_history();
    if history.as_object_mut().and_then(|map| map.remove("offered")).is_some() { save_history(&history); }
}

fn unsafe_env(name: &str) -> bool {
    let key = name.to_ascii_uppercase();
    ["DOTVOICE", "PYTHON", "PYINSTALLER", "_PYI", "WEBVIEW2", "ELECTRON", "COR_", "CORECLR_", "COMPLUS_", "DOTNET_", "APPDOMAIN_MANAGER_"].iter().any(|prefix| key.starts_with(prefix))
        || matches!(key.as_str(), "PATH" | "PSMODULEPATH" | "APPINIT_DLLS" | "__COMPAT_LAYER" | "NODE_OPTIONS" | "DEVPATH")
}

pub fn sanitize_command(command: &mut Command) {
    for (key, _) in std::env::vars_os() { if unsafe_env(&key.to_string_lossy()) { command.env_remove(key); } }
    let system = crate::elevation::windows_folder(true);
    command.env("PATH", &system).env("PSModulePath", system.join("WindowsPowerShell").join("v1.0").join("Modules"));
    command.env("SystemRoot", crate::elevation::windows_folder(false)).env("WINDIR", crate::elevation::windows_folder(false)).env("ComSpec", system.join("cmd.exe"));
    if crate::elevation::token().elevated {
        if let Some(root) = root().filter(|p| p.join("Temp").is_dir()) {
            command.env("TEMP", root.join("Temp")).env("TMP", root.join("Temp"));
        }
    }
}

/// Call before Tauri or the frozen core can interpret user-controlled loader settings.
pub fn prepare_process() {
    if !crate::elevation::token().elevated { return; }
    crate::elevation::set_admin_default_owner();
    for (key, _) in std::env::vars_os() { if unsafe_env(&key.to_string_lossy()) { std::env::remove_var(key); } }
    let system = crate::elevation::windows_folder(true);
    std::env::set_var("PATH", &system);
    std::env::set_var("SystemRoot", crate::elevation::windows_folder(false));
    std::env::set_var("WINDIR", crate::elevation::windows_folder(false));
    std::env::set_var("ComSpec", system.join("cmd.exe"));
    std::env::set_var("PSModulePath", system.join("WindowsPowerShell").join("v1.0").join("Modules"));
    let _ = std::env::set_current_dir(&system);
    unsafe {
        SetDllDirectoryW([0u16].as_ptr());
        SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_DEFAULT_DIRS);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn missing_and_pre_agent_copies_skip_powershell_before_local_fallback() {
        let folder = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().parent().unwrap()
            .join("build").join("review-0.14.5").join(format!("quick-rust-{}", std::process::id()));
        assert!(!folder.exists(), "use a disposable fixture only");
        assert!(!task_can_start(&quick_status_with(None, || panic!("no root must not spawn PowerShell"))));
        assert!(!task_can_start(&quick_status_with(Some(&folder), || panic!("missing root must not spawn PowerShell"))));
        std::fs::create_dir_all(&folder).unwrap();
        std::fs::write(folder.join("DotVoice.exe"), b"old copy fixture").unwrap();
        assert!(!task_can_start(&quick_status_with(Some(&folder), || panic!("old WebView copy must immediately use the local core"))));
        std::fs::write(folder.join("agent.json"), b"{\"agent_protocol\":1}").unwrap();
        let mut calls = 0;
        let copy = quick_status_with(Some(&folder), || { calls += 1; Ok(agent_copy()) });
        assert_eq!(calls, 1, "a candidate gets exactly one Quick result for task and image gates");
        assert!(task_can_start(&copy));
        assert_eq!(copy["task"], "ours");
        assert_eq!(copy["pin"], "ok");
        assert!(copy["source_verified"].is_null(), "Quick never claims that the ordinary installation is verified");
        for invalid in [Ok(Value::Null), Err("fixture status failure".into())] {
            assert!(!task_can_start(&quick_status_with(Some(&folder), || invalid)));
        }
        std::fs::remove_file(folder.join("DotVoice.exe")).unwrap();
        std::fs::remove_file(folder.join("agent.json")).unwrap();
        std::fs::remove_dir(folder).unwrap();
    }

    #[test]
    fn agent_verification_accepts_only_a_verified_protected_copy_without_source_fields() {
        let root = Path::new(r"C:\Program Files\DotVoice");
        let mut copy = agent_copy();
        copy["protected_root"] = json!(root.to_string_lossy());
        assert!(validate_agent_copy(&copy, root).is_ok(), "Verify does not depend on source presence or hashes");
        copy["source_verified"] = json!(false);
        copy["source_error"] = json!("ordinary installation is unavailable");
        assert!(validate_agent_copy(&copy, root).is_ok());
        for (field, value) in [("pin_ok", json!(false)), ("agent_capable", json!(false)), ("agent_protocol", json!(2)),
            ("task_ours", json!(false)), ("task_secure", json!(false)), ("error", json!("unsafe ACL")),
            ("protected_root", json!(r"C:\Users\A\DotVoice"))] {
            let mut bad = copy.clone(); bad[field] = value;
            assert!(validate_agent_copy(&bad, root).is_err(), "{field}");
        }
        assert!(validate_agent_copy(&Value::Null, root).is_err());
    }

    #[test]
    fn old_failure_records_are_migration_context_and_do_not_control_agent_health() {
        let mut copy = agent_copy();
        copy["protected_version"] = json!("0.14.4");
        copy["ui_failure"] = json!({"version":"0.14.4","error":"old failure","at":42});
        add_legacy_ui_status(&mut copy);
        assert_eq!(copy["legacy_ui_failure"], true);
        assert_eq!(protection(&copy), "current");
        assert!(task_can_start(&copy));
        copy["ui_failure"]["version"] = json!("0.14.3");
        add_legacy_ui_status(&mut copy);
        assert_eq!(copy["legacy_ui_failure"], false);
    }

    fn agent_copy() -> Value {
        json!({"task_exists":true,"task_ours":true,"task_secure":true,"task_enabled":true,"pin_ok":true,"agent_capable":true,"agent_protocol":1})
    }

    #[test]
    fn the_task_gate_rejects_old_unknown_disabled_or_invalid_components_before_running() {
        assert!(task_can_start(&agent_copy()));
        for (field, value) in [("agent_protocol", Value::Null), ("agent_protocol", json!(2)), ("agent_protocol", json!("1")),
            ("agent_capable", json!(false)), ("pin_ok", json!(false)), ("task_ours", json!(false)),
            ("task_secure", json!(false)), ("task_enabled", json!(false)), ("task_exists", json!(false)),
            ("legacy_task", json!(true)), ("error", json!("无法读取状态"))] {
            let mut copy = agent_copy(); copy[field] = value;
            assert!(!task_can_start(&copy), "{field}");
        }
        for field in ["agent_protocol", "agent_capable", "pin_ok", "task_ours", "task_secure", "task_enabled", "task_exists"] {
            let mut copy = agent_copy(); copy.as_object_mut().unwrap().remove(field);
            assert!(!task_can_start(&copy), "missing {field}");
        }
        assert!(!task_can_start(&json!({"legacy_task":true,"pin_ok":true})));
        assert!(!task_can_start(&Value::Null));
    }

    #[test]
    fn the_embedded_helper_has_no_byte_order_mark() {
        assert!(helper_source().starts_with("function "), "the helper must begin with its first function");
        assert!(!script("Status", "").unwrap().contains('\u{feff}'));
    }

    #[test]
    fn windows_powershell_loads_the_embedded_helper() {
        // Defines every function and prints a value: nothing is read, changed or elevated.
        let value = run_powershell(&format!("$ErrorActionPreference='Stop'\n{}\n'{{\"loaded\":true}}'", helper_source()));
        assert_eq!(value, Ok(json!({"loaded": true})));
    }

    #[test]
    fn unused_elevation_does_not_verify_the_installation() {
        let mut checks = 0;
        let status = launch_status(false, || false, || { checks += 1; json!({"verified":true}) });
        assert_eq!(checks, 0, "ordinary launches must not hash either installation");
        assert_eq!(status, json!({}));
        assert_eq!(launch_status(false, || true, || json!({"verified":true})), json!({"verified":true}));
        assert_eq!(launch_status(true, || panic!("smoke must not probe tasks"), || panic!("smoke must not verify")), json!({}));
    }

    #[test]
    fn elevated_debug_builds_do_not_start_the_project_python() {
        assert!(uses_project_core(true, false));
        assert!(!uses_project_core(true, true));
        assert!(!uses_project_core(false, false));
    }

    #[test]
    fn smoke_profiles_never_run_at_high_integrity() {
        assert!(runtime_mode(true, true).is_err());
        assert_eq!(runtime_mode(false, true), Ok(()));
        assert_eq!(runtime_mode(true, false), Ok(()));
    }

    #[test]
    fn stale_and_broken_pins_are_distinct_from_a_current_copy() {
        assert_eq!(protection(&json!({"task_exists":true,"pin_ok":true,"agent_capable":true,"agent_protocol":1,"current":false,"refresh_available":true})), "stale");
        assert_eq!(protection(&json!({"task_exists":true,"protected_version":"0.12.0","pin_ok":false})), "mismatch");
        assert_eq!(protection(&json!({"task_exists":true,"legacy_task":true})), "legacy");
    }

    #[test]
    fn a_refresh_offer_requires_a_verified_source_and_a_new_version() {
        let mut copy = json!({"source_verified":true,"source_version":"0.13.0","refresh_available":true});
        assert_eq!(offer_key(&copy).as_deref(), Some("refresh:0.13.0"));
        copy["source_verified"] = json!(false);
        assert_eq!(offer_key(&copy), None, "an unverified update is never offered");
        copy["source_verified"] = json!(true);
        copy["refresh_available"] = json!(false);
        assert_eq!(offer_key(&copy), None, "same or older versions cannot prompt");
        copy["legacy_task"] = json!(true);
        assert_eq!(offer_key(&copy).as_deref(), Some("agent:0.13.0"), "migration can harden the installed version");
        copy["source_version"] = json!("0.14.0");
        assert_eq!(offer_key(&copy).as_deref(), Some("agent:0.14.0"), "a newer version gets its own once-only offer");
    }

    #[test]
    fn child_loader_overrides_are_removed_without_removing_ordinary_user_settings() {
        for key in ["DOTVOICE_CORE", "dotvoice_tidepool_relay", "PYTHONPATH", "PYTHONHOME", "_PYI_APPLICATION_HOME_DIR", "PYINSTALLER_RESET_ENVIRONMENT", "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "PATH", "PSModulePath", "COR_PROFILER_PATH", "COMPLUS_ProfAPI_ProfilerCompatibilitySetting", "DEVPATH", "APPDOMAIN_MANAGER_ASM"] {
            assert!(unsafe_env(key), "{key} can change executable or import resolution");
        }
        for key in ["USERPROFILE", "LOCALAPPDATA", "LANG", "HTTPS_PROXY"] { assert!(!unsafe_env(key), "ordinary setting {key}"); }
    }

    #[test]
    fn embedded_powershell_uses_ascii_transport_for_unicode_without_disk_scripts() {
        assert_eq!(base64(b""), "");
        assert_eq!(base64(b"M"), "TQ==");
        assert_eq!(base64(b"Ma"), "TWE=");
        assert_eq!(base64("中文".as_bytes()), "5Lit5paH");
        assert_eq!(ps_literal("点声's"), "'点声''s'");
        let status = script("Status", "S-1-5-21-1").unwrap();
        assert!(status.contains("function Invoke-DotVoiceProtectedCopy"));
        assert!(status.contains("-Action Status"));
        for action in ["Quick", "Verify"] {
            let input = script(action, "S-1-5-21-1").unwrap();
            let invocation = input.rsplit("try { Invoke-DotVoiceProtectedCopy").next().unwrap();
            assert!(invocation.contains(&format!("-Action {action} -UserSid 'S-1-5-21-1'")));
            assert!(!invocation.contains("-SourceRoot"), "the fast and agent actions do not resolve or inspect the source installation");
        }
        assert!(!status.contains("-File "));
        assert!(!status.contains("| ConvertTo-Json -Depth 8"), "the helper already returns JSON");
        assert!(script("anything", "").is_err());
    }

    #[test]
    fn the_running_app_notices_an_install_without_hashing_every_poll() {
        let folder = std::env::temp_dir().join(format!("dotvoice-install-revision-{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        std::fs::write(folder.join("installed.json"), b"version").unwrap();
        std::fs::write(folder.join("installed-files.json"), b"old").unwrap();
        let before = installation_revision(&folder).unwrap();
        assert_eq!(installation_revision(&folder), Some(before));
        std::fs::write(folder.join("installed-files.json"), b"new manifest").unwrap();
        assert_ne!(installation_revision(&folder), Some(before));
        std::fs::remove_file(folder.join("installed.json")).unwrap();
        std::fs::remove_file(folder.join("installed-files.json")).unwrap();
        std::fs::remove_dir(folder).unwrap();
    }


}
