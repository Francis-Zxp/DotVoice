//! Administrator task consent and medium desktop-token launches. The UI never hands over.

use serde_json::{json, Value};
use std::ffi::c_void;
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::ptr::{null, null_mut};
use std::sync::{atomic::{AtomicBool, Ordering}, OnceLock};
use std::time::{Duration, Instant};
#[cfg(test)]
use std::time::{SystemTime, UNIX_EPOCH};
use windows_sys::Win32::Foundation::{
    CloseHandle, GetLastError, LocalFree, ERROR_CANCELLED, HANDLE, HWND, WAIT_OBJECT_0,
};
#[cfg(test)]
use windows_sys::Win32::Globalization::{MultiByteToWideChar, WideCharToMultiByte, CP_OEMCP};
use windows_sys::Win32::Security::Authorization::{ConvertSidToStringSidW, ConvertStringSidToSidW};
use windows_sys::Win32::Security::{
    DuplicateTokenEx, GetTokenInformation, SecurityImpersonation, SetTokenInformation, TokenElevation, TokenElevationType, TokenElevationTypeLimited,
    TokenOwner, TokenPrimary, TokenUser, TokenIntegrityLevel, TokenSessionId, TOKEN_MANDATORY_LABEL, GetSidSubAuthority, GetSidSubAuthorityCount, TOKEN_ADJUST_DEFAULT, TOKEN_ADJUST_SESSIONID, TOKEN_ASSIGN_PRIMARY, TOKEN_DUPLICATE, TOKEN_ELEVATION,
    TOKEN_ELEVATION_TYPE, TOKEN_OWNER, TOKEN_QUERY, TOKEN_USER,
};
use windows_sys::Win32::System::Com::{CoInitializeEx, CoUninitialize, COINIT_APARTMENTTHREADED, COINIT_DISABLE_OLE1DDE};
use windows_sys::Win32::System::SystemInformation::{GetSystemDirectoryW, GetWindowsDirectoryW};
use windows_sys::Win32::System::Threading::{
    CreateProcessWithTokenW, GetCurrentProcess, GetExitCodeProcess, GetProcessId, OpenProcess, OpenProcessToken, QueryFullProcessImageNameW,
    WaitForSingleObject, CREATE_UNICODE_ENVIRONMENT, PROCESS_NAME_WIN32, PROCESS_QUERY_LIMITED_INFORMATION,
    PROCESS_SYNCHRONIZE, PROCESS_INFORMATION, STARTUPINFOW,
};
use windows_sys::Win32::UI::Shell::{
    ShellExecuteExW, SEE_MASK_FLAG_NO_UI, SEE_MASK_NOASYNC, SEE_MASK_NOCLOSEPROCESS, SHELLEXECUTEINFOW,
};
use windows_sys::Win32::UI::WindowsAndMessaging::{
    AllowSetForegroundWindow, FindWindowW, GetShellWindow, GetWindowThreadProcessId, SW_HIDE,
    MessageBoxW, MB_OK, MB_ICONERROR,
};

#[link(name = "userenv")]
extern "system" {
    fn CreateEnvironmentBlock(environment: *mut *mut c_void, token: HANDLE, inherit: i32) -> i32;
    fn DestroyEnvironmentBlock(environment: *const c_void) -> i32;
}

pub const TASK_NAME: &str = "DotVoice (管理员)";
/// The task's own start: elevated by the task, never handed over again.
pub const FROM_TASK: &str = "--elevated-task";
/// Started by the relauncher's fallback: stay as is, never hand over again.
pub const NO_ELEVATE: &str = "--no-elevate";
pub const HIDDEN: &str = "--hidden";
const HELPER: &str = "--elevation-task";
const CONSENT: &str = "--elevation-consent";
const RELAUNCH: &str = "--relaunch";
const CREATE_NO_WINDOW: u32 = 0x0800_0000;
/// How long the relauncher waits for the old instance (its core may take 45 s to let go).
const OLD_INSTANCE_WAIT: Duration = Duration::from_secs(90);
/// How long a UAC prompt may stay open.
const UAC_WAIT: Duration = Duration::from_secs(300);
static TASK_EXISTS: OnceLock<AtomicBool> = OnceLock::new();

// Helper exit codes (the elevated helper reports through its exit code only).
const EXIT_OK: i32 = 0;
const EXIT_FAILED: i32 = 1;
const EXIT_NOT_ELEVATED: i32 = 2;
const EXIT_OTHER_ACCOUNT: i32 = 3;
const EXIT_SCHTASKS: i32 = 10; // + schtasks' own exit code

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Token {
    pub elevated: bool,
    /// An administrator account behind UAC (a split token), or already elevated.
    pub can_elevate: bool,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum TaskState {
    Missing,
    /// Registered for this DotVoice.exe.
    Ours,
    /// Registered for another copy (a moved portable folder, a development build).
    Other(String),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Relaunch { Normal }

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TaskOp {
    Create,
    Refresh,
    Delete,
    Uninstall,
}

impl TaskOp {
    fn word(self) -> &'static str {
        match self {
            TaskOp::Create => "create",
            TaskOp::Refresh => "refresh",
            TaskOp::Delete => "delete",
            TaskOp::Uninstall => "uninstall",
        }
    }
}

// -- pure parts (unit-tested) ---------------------------------------------------------

#[cfg(test)]
fn xml_escape(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\'' => out.push_str("&apos;"),
            _ => out.push(c),
        }
    }
    out
}

#[cfg(test)]
fn xml_unescape(text: &str) -> String {
    text.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", "\"").replace("&apos;", "'").replace("&amp;", "&")
}

/// The logon task. Battery and time limits are off (a laptop on battery, a PC up for
/// weeks); priority 4 is a normal process (the scheduler's default 7 is below normal).
#[cfg(test)]
fn task_xml(exe: &Path, sid: &str) -> String {
    let command = xml_escape(&exe.to_string_lossy());
    let folder = xml_escape(&exe.parent().map(|p| p.to_string_lossy().into_owned()).unwrap_or_default());
    let sid = xml_escape(sid);
    format!(
        r#"<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Author>DotVoice</Author>
    <Description>点声 DotVoice：登录 Windows 时以管理员身份在后台启动，让模拟点击和输入也能用于以管理员权限运行的窗口。在点声 设置 → 通用 → 兼容管理员权限窗口 关闭，或卸载点声，会删除此任务。</Description>
    <URI>\{name}</URI>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{sid}</UserId>
      <Delay>PT5S</Delay>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{sid}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>false</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>4</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{command}</Command>
      <Arguments>{hidden} {from_task}</Arguments>
      <WorkingDirectory>{folder}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"#,
        name = xml_escape(TASK_NAME),
        hidden = HIDDEN,
        from_task = FROM_TASK,
    )
}

/// schtasks /XML wants UTF-16 (little endian, with a byte order mark).
#[cfg(test)]
fn utf16_file(text: &str) -> Vec<u8> {
    let mut bytes = vec![0xFF, 0xFE];
    for unit in text.encode_utf16() {
        bytes.extend_from_slice(&unit.to_le_bytes());
    }
    bytes
}

#[cfg(test)]
fn element(xml: &str, name: &str) -> Option<String> {
    let open = format!("<{name}>");
    let close = format!("</{name}>");
    let start = xml.find(&open)? + open.len();
    let end = start + xml[start..].find(&close)?;
    Some(xml_unescape(xml[start..end].trim()))
}

/// The task's program (`<Command>`), as `schtasks /Query /XML` prints it.
#[cfg(test)]
fn task_command(xml: &str) -> Option<String> {
    element(xml, "Command").map(|c| c.trim_matches('"').to_string()).filter(|c| !c.is_empty())
}

pub fn same_path(a: &str, b: &Path) -> bool {
    let norm = |s: &str| s.trim().trim_matches('"').replace('/', "\\").trim_end_matches('\\').to_lowercase();
    norm(a) == norm(&b.to_string_lossy())
}

/// What the query printed (None: no such task) says about this DotVoice.exe.
#[cfg(test)]
fn classify(xml: Option<&str>, exe: &Path) -> TaskState {
    match xml.and_then(task_command) {
        None => TaskState::Missing,
        Some(command) if same_path(&command, exe) => TaskState::Ours,
        Some(command) => TaskState::Other(command),
    }
}

/// As [`classify`], for a query printed through a code page that turns what it cannot show
/// into '?' (an English system, a Chinese user name): `lossy` makes the same trip with this
/// exe's path. '?' is never part of a real path.
#[cfg(test)]
fn classify_printed(xml: Option<&str>, exe: &Path, lossy: impl Fn(&str) -> String) -> TaskState {
    match classify(xml, exe) {
        TaskState::Other(command) if command.contains('?') && same_path(&command, Path::new(&lossy(&exe.to_string_lossy()))) => {
            TaskState::Ours
        }
        state => state,
    }
}

/// Should a fresh, first instance hand over to the elevated task? `task` (a schtasks
/// query, ~60 ms) runs only for an administrator account that is not elevated yet.
#[cfg(test)]
fn classify_installations(xml: Option<&str>, exe: &Path, protected: Option<&Path>, source: Option<&Path>) -> TaskState {
    for candidate in [Some(exe), protected, source].into_iter().flatten() {
        if classify_printed(xml, candidate, oem_lossy) == TaskState::Ours { return TaskState::Ours; }
    }
    classify_printed(xml, exe, oem_lossy)
}

fn relaunch_uses_medium(elevated: bool) -> bool { elevated }

fn medium_environment(token: HANDLE, create: impl FnOnce(HANDLE, bool) -> Result<Vec<u16>, AdminError>) -> Result<Vec<u16>, AdminError> {
    let block = create(token, false)?;
    let mut environment = Vec::with_capacity(block.len());
    for entry in block.split(|unit| *unit == 0).take_while(|entry| !entry.is_empty()) {
        let name = entry.split(|unit| *unit == b'=' as u16).next().unwrap_or_default();
        if String::from_utf16_lossy(name).to_ascii_uppercase().starts_with("WEBVIEW2") { continue; }
        environment.extend_from_slice(entry);
        environment.push(0);
    }
    if environment.is_empty() { environment.push(0); }
    environment.push(0);
    Ok(environment)
}

fn create_user_environment(token: HANDLE, inherit: bool) -> Result<Vec<u16>, AdminError> {
    struct Environment(*mut c_void);
    impl Drop for Environment {
        fn drop(&mut self) {
            if !self.0.is_null() { unsafe { DestroyEnvironmentBlock(self.0); } }
        }
    }
    unsafe {
        let mut environment = Environment(null_mut());
        if CreateEnvironmentBlock(&mut environment.0, token, i32::from(inherit)) == 0 {
            return Err(AdminError::Failed("无法读取普通权限用户环境，请从普通权限快捷方式重新打开点声".into()));
        }
        let units = environment.0 as *const u16;
        let mut len = 0;
        while *units.add(len) != 0 || *units.add(len + 1) != 0 { len += 1; }
        Ok(std::slice::from_raw_parts(units, len + 2).to_vec())
    }
}

fn automatic_elevation_allowed_with(args: impl IntoIterator<Item = impl AsRef<str>>) -> bool {
    !args.into_iter().any(|arg| arg.as_ref() == NO_ELEVATE)
}

/// Recovery starts must keep their opt-out through core retries and reconciliation.
pub fn automatic_elevation_allowed() -> bool {
    automatic_elevation_allowed_with(std::env::args())
}

/// One Windows command-line argument (CommandLineToArgvW rules), for ShellExecute.
pub fn quote_arg(arg: &str) -> String {
    if !arg.is_empty() && !arg.contains([' ', '\t', '"']) {
        return arg.to_string();
    }
    let mut out = String::from("\"");
    let mut slashes = 0;
    for c in arg.chars() {
        match c {
            '\\' => slashes += 1,
            '"' => {
                out.push_str(&"\\".repeat(slashes * 2 + 1));
                out.push('"');
                slashes = 0;
            }
            _ => {
                out.push_str(&"\\".repeat(slashes));
                out.push(c);
                slashes = 0;
            }
        }
    }
    out.push_str(&"\\".repeat(slashes * 2));
    out.push('"');
    out
}

/// The elevated helper's parameters (ShellExecute "runas").
pub fn helper_params(op: TaskOp, sid: &str) -> String {
    [HELPER, op.word(), sid].iter().map(|a| quote_arg(a)).collect::<Vec<_>>().join(" ")
}

pub fn relaunch_args(pid: u32, _how: Relaunch) -> Vec<String> {
    vec![RELAUNCH.into(), pid.to_string(), "normal".into()]
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Helper {
    Task(TaskOp, String),
    /// The elevated app's window owns the UAC prompt: a windowless helper's prompt only flashes
    /// in the taskbar.
    Consent(TaskOp, String, isize),
    Relaunch(u32, Relaunch),
}

/// `DotVoice.exe --elevation-task create <sid>` / `--relaunch <pid> <how>`: a helper run
/// that never becomes an app instance. Anything else (or malformed) is a normal start.
pub fn parse_helper(args: &[String]) -> Option<Helper> {
    match args.get(1).map(String::as_str)? {
        HELPER | CONSENT => {
            let op = match args.get(2).map(String::as_str)? {
                "create" => TaskOp::Create,
                "refresh" => TaskOp::Refresh,
                "delete" => TaskOp::Delete,
                "uninstall" => TaskOp::Uninstall,
                _ => return None,
            };
            let sid = args.get(3)?;
            let owner = args.get(4).and_then(|hwnd| hwnd.parse::<isize>().ok()).unwrap_or(0);
            sid.starts_with("S-1-").then(|| if args[1] == CONSENT { Helper::Consent(op, sid.clone(), owner) } else { Helper::Task(op, sid.clone()) })
        }
        RELAUNCH => {
            let pid = args.get(2)?.parse::<u32>().ok().filter(|p| *p != 0)?;
            let how = match args.get(3).map(String::as_str)? {
                "normal" => Relaunch::Normal,
                _ => return None,
            };
            Some(Helper::Relaunch(pid, how))
        }
        _ => None,
    }
}

pub fn helper_error(op: TaskOp, code: u32) -> String {
    match code as i32 {
        EXIT_OTHER_ACCOUNT => "管理员确认用的是另一个 Windows 账户，设置未更改；请用当前账户确认（当前账户需要是管理员）".into(),
        EXIT_NOT_ELEVATED => "没有获得管理员权限，设置未更改".into(),
        c if c >= EXIT_SCHTASKS => format!(
            "无法{}计划任务「{TASK_NAME}」（schtasks 返回 {}）",
            if op == TaskOp::Create { "登记" } else { "删除" },
            c - EXIT_SCHTASKS
        ),
        c => format!("管理员操作没有完成（代码 {c}），设置未更改"),
    }
}

// -- Windows ----------------------------------------------------------------------------

fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain(std::iter::once(0)).collect()
}

fn wide_os(path: &Path) -> Vec<u16> {
    use std::os::windows::ffi::OsStrExt;
    path.as_os_str().encode_wide().chain(std::iter::once(0)).collect()
}

#[cfg(test)]
fn now_secs() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0)
}

pub fn token() -> Token {
    unsafe {
        let mut handle: HANDLE = null_mut();
        if OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut handle) == 0 {
            return Token { elevated: false, can_elevate: false };
        }
        let mut size = 0u32;
        let mut elevation = TOKEN_ELEVATION { TokenIsElevated: 0 };
        let ok = GetTokenInformation(
            handle,
            TokenElevation,
            &mut elevation as *mut _ as *mut c_void,
            std::mem::size_of::<TOKEN_ELEVATION>() as u32,
            &mut size,
        );
        let mut kind: TOKEN_ELEVATION_TYPE = 0;
        let typed = GetTokenInformation(
            handle,
            TokenElevationType,
            &mut kind as *mut _ as *mut c_void,
            std::mem::size_of::<TOKEN_ELEVATION_TYPE>() as u32,
            &mut size,
        );
        CloseHandle(handle);
        let elevated = ok != 0 && elevation.TokenIsElevated != 0;
        Token { elevated, can_elevate: elevated || (typed != 0 && kind == TokenElevationTypeLimited) }
    }
}

pub fn admin_default_owner() -> bool {
    unsafe {
        let mut handle = null_mut();
        if OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut handle) == 0 { return false; }
        let mut needed = 0;
        GetTokenInformation(handle, TokenOwner, null_mut(), 0, &mut needed);
        let mut buffer = vec![0usize; (needed as usize).div_ceil(std::mem::size_of::<usize>())];
        let got = GetTokenInformation(handle, TokenOwner, buffer.as_mut_ptr() as _, needed, &mut needed);
        CloseHandle(handle);
        if got == 0 || buffer.is_empty() { return false; }
        let owner = &*(buffer.as_ptr() as *const TOKEN_OWNER);
        let mut text = null_mut();
        if ConvertSidToStringSidW(owner.Owner, &mut text) == 0 { return false; }
        let len = (0..).take_while(|&i| *text.add(i) != 0).count();
        let sid = String::from_utf16_lossy(std::slice::from_raw_parts(text, len));
        LocalFree(text as _);
        matches!(sid.as_str(), "S-1-5-32-544" | "S-1-5-18")
    }
}

pub fn show_error(title: &str, message: &str) {
    unsafe { MessageBoxW(null_mut(), wide(message).as_ptr(), wide(title).as_ptr(), MB_OK | MB_ICONERROR); }
}

pub fn set_admin_default_owner() {
    if admin_default_owner() { return; }
    unsafe {
        let mut handle = null_mut();
        if OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY | TOKEN_ADJUST_DEFAULT, &mut handle) == 0 { return; }
        let mut sid = null_mut();
        if ConvertStringSidToSidW(wide("S-1-5-32-544").as_ptr(), &mut sid) != 0 {
            let owner = TOKEN_OWNER { Owner: sid };
            SetTokenInformation(handle, TokenOwner, &owner as *const _ as _, std::mem::size_of::<TOKEN_OWNER>() as u32);
            LocalFree(sid as _);
        }
        CloseHandle(handle);
    }
}

/// This process's user SID ("S-1-5-21-…").
pub fn current_user_sid() -> Option<String> {
    unsafe {
        let mut handle: HANDLE = null_mut();
        if OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut handle) == 0 {
            return None;
        }
        let sid = token_user_sid(handle);
        CloseHandle(handle);
        sid
    }
}

fn token_user_sid(handle: HANDLE) -> Option<String> {
    unsafe {
        let mut size = 0u32;
        GetTokenInformation(handle, TokenUser, null_mut(), 0, &mut size);
        let mut buffer = vec![0u64; (size as usize).div_ceil(8).max(1)];
        if GetTokenInformation(handle, TokenUser, buffer.as_mut_ptr() as *mut c_void, size, &mut size) == 0 {
            return None;
        }
        let user = &*(buffer.as_ptr() as *const TOKEN_USER);
        let mut text = null_mut::<u16>();
        if ConvertSidToStringSidW(user.User.Sid, &mut text) == 0 || text.is_null() {
            return None;
        }
        let len = (0..).take_while(|&i| *text.add(i) != 0).count();
        let sid = String::from_utf16_lossy(std::slice::from_raw_parts(text, len));
        LocalFree(text as *mut c_void);
        Some(sid)
    }
}

pub fn windows_folder(system: bool) -> PathBuf {
    let mut buffer = [0u16; 512];
    let len = unsafe {
        if system {
            GetSystemDirectoryW(buffer.as_mut_ptr(), buffer.len() as u32)
        } else {
            GetWindowsDirectoryW(buffer.as_mut_ptr(), buffer.len() as u32)
        }
    } as usize;
    if len == 0 || len >= buffer.len() {
        let root = r"\\?\GLOBALROOT\SystemRoot";
        return if system { PathBuf::from(root).join("System32") } else { PathBuf::from(root) };
    }
    PathBuf::from(String::from_utf16_lossy(&buffer[..len]))
}

/// schtasks.exe by its full path (never whatever PATH finds), without a console window.
fn schtasks() -> Command {
    let mut command = Command::new(windows_folder(true).join("schtasks.exe"));
    command.creation_flags(CREATE_NO_WINDOW).stdin(Stdio::null()).stderr(Stdio::null());
    crate::protected::sanitize_command(&mut command);
    command
}

/// schtasks prints in the console (OEM) code page: GBK on a Chinese system.
#[cfg(test)]
fn decode_oem(bytes: &[u8]) -> String {
    if bytes.starts_with(&[0xFF, 0xFE]) {
        let units: Vec<u16> = bytes[2..].chunks_exact(2).map(|p| u16::from_le_bytes([p[0], p[1]])).collect();
        return String::from_utf16_lossy(&units);
    }
    if bytes.is_empty() || bytes.len() > i32::MAX as usize {
        return String::new();
    }
    unsafe {
        let len = MultiByteToWideChar(CP_OEMCP, 0, bytes.as_ptr(), bytes.len() as i32, null_mut(), 0);
        if len <= 0 {
            return String::from_utf8_lossy(bytes).into_owned();
        }
        let mut units = vec![0u16; len as usize];
        MultiByteToWideChar(CP_OEMCP, 0, bytes.as_ptr(), bytes.len() as i32, units.as_mut_ptr(), len);
        String::from_utf16_lossy(&units)
    }
}

/// `text` after a trip through the OEM code page, as schtasks prints it.
#[cfg(test)]
fn oem_lossy(text: &str) -> String {
    let units: Vec<u16> = text.encode_utf16().collect();
    if units.is_empty() || units.len() > i32::MAX as usize {
        return text.to_string();
    }
    unsafe {
        let len = WideCharToMultiByte(CP_OEMCP, 0, units.as_ptr(), units.len() as i32, null_mut(), 0, null(), null_mut());
        if len <= 0 {
            return text.to_string();
        }
        let mut bytes = vec![0u8; len as usize];
        WideCharToMultiByte(CP_OEMCP, 0, units.as_ptr(), units.len() as i32, bytes.as_mut_ptr(), len, null(), null_mut());
        decode_oem(&bytes)
    }
}

pub fn exe() -> Option<PathBuf> {
    std::env::current_exe().ok()
}

/// Share one cheap registration query across startup and core retries.
pub fn task_exists() -> bool {
    cached_task_exists(&TASK_EXISTS, || schtasks().args(["/Query", "/TN", TASK_NAME]).stdout(Stdio::null()).status().is_ok_and(|status| status.success()))
}

fn cached_task_exists(cache: &OnceLock<AtomicBool>, query: impl FnOnce() -> bool) -> bool {
    cache.get_or_init(|| AtomicBool::new(query())).load(Ordering::SeqCst)
}

/// Does a safe, enabled headless-agent task exist? No payload or source hashing.
pub fn query_task() -> TaskState {
    let copy = crate::protected::quick_status();
    match copy["task"].as_str() {
        Some("ours") if crate::protected::task_can_start(&copy) => TaskState::Ours,
        Some("ours") => TaskState::Other(copy["task_path"].as_str().unwrap_or("管理员副本或任务权限校验失败").to_string()),
        Some("other") => TaskState::Other(copy["task_path"].as_str().unwrap_or("权限不安全或属于其他副本").to_string()),
        _ => TaskState::Missing,
    }
}

fn run_schtasks(args: &[&str]) -> Result<(), i32> {
    match schtasks().args(args).stdout(Stdio::null()).status() {
        Ok(status) if status.success() => Ok(()),
        Ok(status) => Err(status.code().unwrap_or(1).clamp(1, 200)),
        Err(_) => Err(1),
    }
}

fn run_task() -> Result<(), i32> {
    run_schtasks(&["/Run", "/TN", TASK_NAME]).map_err(|c| EXIT_SCHTASKS + c)
}

/// Wait for the old instance to be gone (its single-instance lock with it). A pid that
/// meanwhile belongs to another program means it is gone already.
fn wait_for_exit(pid: u32, wait: Duration) -> bool {
    unsafe {
        let handle = OpenProcess(PROCESS_SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
        if handle.is_null() {
            return true; // already gone
        }
        let mut buffer = [0u16; 1024];
        let mut len = buffer.len() as u32;
        let named = QueryFullProcessImageNameW(handle, PROCESS_NAME_WIN32, buffer.as_mut_ptr(), &mut len) != 0;
        let ours = !named || [exe(), crate::protected::root().map(|p|p.join("DotVoice.exe")), crate::protected::source_root().map(|p|p.join("DotVoice.exe"))].into_iter().flatten()
            .any(|exe|same_path(&String::from_utf16_lossy(&buffer[..len as usize]), &exe));
        let done = !ours
            || WaitForSingleObject(handle, wait.as_millis().min(u32::MAX as u128 - 1) as u32) == WAIT_OBJECT_0;
        CloseHandle(handle);
        done
    }
}

fn start_plain(exe: &Path, args: &[String]) -> bool {
    let mut command = Command::new(exe);
    if token().elevated { crate::protected::sanitize_command(&mut command); }
    command.args(args).creation_flags(CREATE_NO_WINDOW).spawn().is_ok()
}

/// A medium-integrity start from an elevated process: explorer.exe hands the launch to
/// the running (non-elevated) shell. It shows the main window (no arguments get through).
fn start_unelevated() -> bool {
    let Some(exe) = crate::protected::source_root().map(|p| p.join("DotVoice.exe")).filter(|p| p.is_file()).or_else(exe) else { return false };
    if !token().elevated {
        return start_plain(&exe, &[]);
    }
    Command::new(windows_folder(false).join("explorer.exe")).arg(&exe).spawn().is_ok()
}

fn source_exe_with(root: Option<PathBuf>, is_file: impl FnOnce(&Path) -> bool) -> Result<PathBuf, AdminError> {
    root.map(|root| root.join("DotVoice.exe")).filter(|path| is_file(path))
        .ok_or_else(|| AdminError::Failed("找不到点声的普通安装副本，请先重新安装点声".into()))
}

fn source_exe() -> Result<PathBuf, AdminError> {
    source_exe_with(crate::protected::source_root(), Path::is_file)
}

fn run_relaunch(pid: u32, _how: Relaunch) -> i32 {
    if !wait_for_exit(pid, OLD_INSTANCE_WAIT) { return EXIT_FAILED; }
    if start_unelevated() { EXIT_OK } else { EXIT_FAILED }
}

/// Every /Run is checked at the point of use (`copy` is a Quick taken just now); old
/// WebView tasks are never started.
pub fn start_agent_task(copy: &serde_json::Value) -> Result<(), String> {
    start_agent_task_with(copy, run_task)
}

fn start_agent_task_with(copy: &Value, run: impl FnOnce() -> Result<(), i32>) -> Result<(), String> {
    if !crate::protected::task_can_start(copy) { return Err("管理员组件需要更新，点声已使用普通模式，请重新加固。".into()); }
    run().map_err(|code|format!("管理员核心启动失败（代码 {code}），点声已使用普通模式。"))
}

fn run_task_helper(op: TaskOp, sid: &str) -> i32 {
    if !token().elevated {
        return EXIT_NOT_ELEVATED;
    }
    match current_user_sid() {
        Some(own) if own.eq_ignore_ascii_case(sid) => {}
        Some(_) => return EXIT_OTHER_ACCOUNT, // UAC used another administrator's credentials
        None => return EXIT_FAILED,
    }
    let action = match op { TaskOp::Create => "Enable", TaskOp::Refresh => "Refresh", TaskOp::Delete | TaskOp::Uninstall => "Remove" };
    match crate::protected::run_script(action, sid) {
        Ok(_) => EXIT_OK,
        Err(error) => {
            show_error("点声 · 管理员副本", &error);
            EXIT_FAILED
        }
    }
}

/// main(): run a helper (and exit with its code) instead of the app, if asked to.
pub fn run_helper() -> Option<i32> {
    let args: Vec<String> = std::env::args().collect();
    Some(match parse_helper(&args)? {
        Helper::Task(op, sid) => run_task_helper(op, &sid),
        Helper::Consent(op, sid, owner) => match run_as_admin(&helper_params(op, &sid), owner) {
            Ok(code) => code as i32,
            Err(AdminError::Cancelled) => ERROR_CANCELLED as i32,
            Err(_) => EXIT_FAILED,
        },
        Helper::Relaunch(pid, how) => run_relaunch(pid, how),
    })
}

/// An already elevated app uses its linked medium token so each copy replacement
/// still has a real Windows consent prompt, rather than silently inheriting elevation.
fn run_with_consent(op: TaskOp, sid: &str, owner: isize) -> Result<u32, AdminError> {
    if !token().elevated { return run_as_admin(&helper_params(op, sid), owner); }
    // A helper under Program Files is mistaken for a second protected main instance.
    let exe = source_exe()?;
    let handle = start_medium(&exe, &[CONSENT.into(), op.word().into(), sid.into(), owner.to_string()])?;
    unsafe {
        // The helper starts from the Secondary Logon service, not from this foreground app.
        AllowSetForegroundWindow(GetProcessId(handle));
        let waited = WaitForSingleObject(handle, UAC_WAIT.as_millis() as u32);
        let mut code = 1;
        let got = GetExitCodeProcess(handle, &mut code);
        CloseHandle(handle);
        if waited != WAIT_OBJECT_0 || got == 0 { return Err(AdminError::Failed("管理员确认未完成".into())); }
        if code == ERROR_CANCELLED { return Err(AdminError::Cancelled); }
        Ok(code)
    }
}

/// Whether a token is elevated; None when Windows will not say.
fn token_elevated(handle: HANDLE) -> Option<bool> {
    let mut elevation = TOKEN_ELEVATION { TokenIsElevated: 0 };
    let mut size = 0u32;
    let ok = unsafe { GetTokenInformation(handle, TokenElevation, &mut elevation as *mut _ as *mut c_void, std::mem::size_of::<TOKEN_ELEVATION>() as u32, &mut size) };
    (ok != 0).then_some(elevation.TokenIsElevated != 0)
}

/// The desktop shell's token as a primary token: this account's own non-elevated token, which an
/// elevated process can start a medium-integrity one with. The linked token cannot: without
/// SeTcbPrivilege Windows hands out only an identification token (DuplicateTokenEx: error 1346),
/// so up to 0.14.1 every update from an elevated copy failed before its UAC prompt.
pub fn shell_token() -> Result<HANDLE, AdminError> {
    let refused = || AdminError::Failed("无法请求新的管理员确认：没有找到当前账户的 Windows 桌面（资源管理器），设置未更改".into());
    unsafe {
        let shell = GetShellWindow();
        let mut pid = 0u32;
        if shell.is_null() || GetWindowThreadProcessId(shell, &mut pid) == 0 || pid == 0 { return Err(refused()); }
        let process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
        if process.is_null() { return Err(refused()); }
        let mut token = null_mut();
        let opened = OpenProcessToken(process, TOKEN_QUERY | TOKEN_DUPLICATE, &mut token);
        CloseHandle(process);
        if opened == 0 { return Err(refused()); }
        // Only this account's own desktop, and not an elevated one: that would skip the UAC prompt.
        let own = matches!((token_user_sid(token), current_user_sid()), (Some(shell), Some(own)) if shell.eq_ignore_ascii_case(&own));
        let mut primary = null_mut();
        let duplicated = own && token_elevated(token) == Some(false) && medium_desktop_token(token)
            && DuplicateTokenEx(token, TOKEN_QUERY | TOKEN_DUPLICATE | TOKEN_ASSIGN_PRIMARY | TOKEN_ADJUST_DEFAULT | TOKEN_ADJUST_SESSIONID, null(), SecurityImpersonation, TokenPrimary, &mut primary) != 0;
        CloseHandle(token);
        if duplicated { Ok(primary) } else { Err(refused()) }
    }
}

/// `attempt` until it succeeds, or its last error once `limit` has passed.
fn keep_trying<T, E>(limit: Duration, pause: Duration, mut attempt: impl FnMut() -> Result<T, E>) -> Result<T, E> {
    let until = Instant::now() + limit;
    loop {
        match attempt() {
            Ok(value) => return Ok(value),
            Err(error) if Instant::now() + pause >= until => return Err(error),
            Err(_) => std::thread::sleep(pause),
        }
    }
}

fn shell_up() -> bool { unsafe { !GetShellWindow().is_null() } }

fn taskbar_up() -> bool { unsafe { !FindWindowW(wide("Shell_TrayWnd").as_ptr(), null()).is_null() } }

/// How long this session's desktop took to come up: zero when it was there already (any start but
/// the one at logon), None when it is still missing after `limit`. The taskbar follows Explorer's
/// desktop window at once (a replaced shell may have none: ten seconds at most), and takes its
/// icons a moment later (`settle`): an icon refused by then would be missing all session.
fn wait_for_desktop(limit: Duration, settle: Duration) -> Option<Duration> {
    if shell_up() { return Some(Duration::ZERO); }
    let began = Instant::now();
    let poll = Duration::from_millis(200);
    keep_trying(limit, poll, || shell_up().then_some(()).ok_or(())).ok()?;
    let _ = keep_trying(Duration::from_secs(10), poll, || taskbar_up().then_some(()).ok_or(()));
    std::thread::sleep(settle);
    Some(began.elapsed())
}

/// The agent opens the interface with the desktop's ordinary token. The logon task runs before
/// Explorer has made that desktop (real PC, 2026-11-30: the agent asked 0.3 s after explorer.exe was
/// created), and up to 0.14.10 it gave up there: with 兼容管理员权限窗口 on, DotVoice never came up
/// at logon. So the desktop is waited for, and a start that fails is tried again for a while (the
/// Secondary Logon service behind it starts on demand). With the wait it took, for the log.
pub fn open_interface(exe: &Path, args: &[String], limit: Duration) -> Result<(Interface, Duration), String> {
    let waited = wait_for_desktop(limit, Duration::from_secs(2));
    let retry = Duration::from_secs(if waited == Some(Duration::ZERO) { 5 } else { 30 });
    match keep_trying(retry, Duration::from_secs(1), || start_medium(exe, args)) {
        Ok(handle) => Ok((Interface(handle), waited.unwrap_or(limit))),
        Err(_) if waited.is_none() => Err(format!("登录后 {} 秒内没有等到 Windows 桌面", limit.as_secs())),
        Err(AdminError::Failed(error)) => Err(error),
        Err(AdminError::Cancelled) => Err("已取消".into()),
    }
}

/// The interface an agent has opened.
pub struct Interface(HANDLE);
impl Interface {
    /// Its exit code once it has ended.
    pub fn exit_code(&self) -> Option<u32> {
        let mut code = 0u32;
        unsafe { (WaitForSingleObject(self.0, 0) == WAIT_OBJECT_0 && GetExitCodeProcess(self.0, &mut code) != 0).then_some(code) }
    }
}
impl Drop for Interface { fn drop(&mut self) { unsafe { CloseHandle(self.0); } } }

pub fn start_medium(exe: &Path, args: &[String]) -> Result<HANDLE, AdminError> {
    let token = shell_token()?;
    unsafe {
        // The protected parent's cache and temporary folders are not writable at medium integrity.
        let environment = match medium_environment(token, create_user_environment) {
            Ok(environment) => environment,
            Err(error) => { CloseHandle(token); return Err(error); }
        };
        let line = std::iter::once(quote_arg(&exe.to_string_lossy())).chain(args.iter().map(|arg|quote_arg(arg))).collect::<Vec<_>>().join(" ");
        let mut line = wide(&line);
        let mut startup: STARTUPINFOW = std::mem::zeroed();
        startup.cb = std::mem::size_of::<STARTUPINFOW>() as u32;
        let mut process: PROCESS_INFORMATION = std::mem::zeroed();
        let launched = CreateProcessWithTokenW(token, 0, wide_os(&exe).as_ptr(), line.as_mut_ptr(), CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT, environment.as_ptr() as *const c_void, wide_os(&windows_folder(true)).as_ptr(), &startup, &mut process);
        let error = GetLastError();
        CloseHandle(token);
        if launched == 0 {
            return Err(AdminError::Failed(format!("无法以普通权限请求新的管理员确认（Windows 错误 {error}），设置未更改")));
        }
        CloseHandle(process.hThread);
        Ok(process.hProcess)
    }
}

/// Used only when a second ordinary start arrives during explicit exit.
pub fn spawn_relauncher(how: Relaunch) -> Result<(), String> {
    let program = crate::protected::source_root().map(|p|p.join("DotVoice.exe")).filter(|p|p.is_file()).or_else(exe).ok_or("找不到点声程序路径")?;
    let args = relaunch_args(std::process::id(), how);
    if relaunch_uses_medium(token().elevated) {
        let handle = start_medium(&program, &args).map_err(|_| "无法安排普通权限重启".to_string())?;
        unsafe { CloseHandle(handle); }
        return Ok(());
    }
    Command::new(program).args(args).creation_flags(CREATE_NO_WINDOW).spawn().map(|_|()).map_err(|e|e.to_string())
}

/// A real desktop primary token must have exactly Medium IL and this session.
fn medium_desktop_token(handle: HANDLE) -> bool {
    unsafe {
        let mut length = 0;
        GetTokenInformation(handle, TokenIntegrityLevel, null_mut(), 0, &mut length);
        let mut buffer = vec![0usize; (length as usize + 7) / 8];
        if length == 0 || GetTokenInformation(handle, TokenIntegrityLevel, buffer.as_mut_ptr() as _, length, &mut length) == 0 { return false; }
        let label = &*(buffer.as_ptr() as *const TOKEN_MANDATORY_LABEL);
        let count = *GetSidSubAuthorityCount(label.Label.Sid);
        if count == 0 || *GetSidSubAuthority(label.Label.Sid, (count - 1) as u32) != 0x2000 {return false;}
        let mut session = 0u32;
        if GetTokenInformation(handle, TokenSessionId, &mut session as *mut _ as _, 4, &mut length) == 0 {return false;}
        let mut own_session = 0u32;
        let mut own = null_mut();
        if OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut own) == 0 { return false; }
        let queried = GetTokenInformation(own, TokenSessionId, &mut own_session as *mut _ as _, 4, &mut length);
        CloseHandle(own);
        queried != 0 && session == own_session
    }
}

#[derive(Debug, PartialEq, Eq)]
pub enum AdminError {
    Cancelled,
    Failed(String),
}

/// Run this DotVoice.exe elevated with `params` (one UAC prompt, owned by `owner` so it
/// comes to the front) and wait for its exit code. Blocking: call off the main thread.
fn run_as_admin(params: &str, owner: isize) -> Result<u32, AdminError> {
    let exe = source_exe()?;
    let file = wide_os(&exe);
    let params = wide(params);
    let verb = wide("runas");
    unsafe {
        let com = CoInitializeEx(null(), (COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE) as u32);
        let mut info: SHELLEXECUTEINFOW = std::mem::zeroed();
        info.cbSize = std::mem::size_of::<SHELLEXECUTEINFOW>() as u32;
        info.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_FLAG_NO_UI | SEE_MASK_NOASYNC;
        info.hwnd = owner as HWND;
        info.lpVerb = verb.as_ptr();
        info.lpFile = file.as_ptr();
        info.lpParameters = params.as_ptr();
        info.nShow = SW_HIDE;
        let launched = ShellExecuteExW(&mut info);
        let error = GetLastError();
        if com >= 0 {
            CoUninitialize();
        }
        if launched == 0 {
            return Err(if error == ERROR_CANCELLED {
                AdminError::Cancelled
            } else {
                AdminError::Failed(format!("无法请求管理员权限（Windows 错误 {error}）"))
            });
        }
        if info.hProcess.is_null() {
            return Err(AdminError::Failed("管理员操作没有启动".into()));
        }
        let waited = WaitForSingleObject(info.hProcess, UAC_WAIT.as_millis() as u32);
        let mut code = 1u32;
        let got = GetExitCodeProcess(info.hProcess, &mut code);
        CloseHandle(info.hProcess);
        if waited != WAIT_OBJECT_0 || got == 0 {
            // Closing the handle does not stop the helper: it may still finish, so never claim nothing changed.
            return Err(AdminError::Failed("管理员操作 5 分钟内没有完成，结果待确认：请稍后在设置里查看管理员组件的状态".into()));
        }
        Ok(code)
    }
}

/// Create or delete the task, elevating through UAC when this instance is not elevated.
/// Blocking (a UAC prompt may stay open): call off the main thread.
pub fn change_task(op: TaskOp, owner: isize) -> Result<(), String> {
    let token = token();
    let sid = current_user_sid().ok_or("无法读取当前 Windows 账户")?;
    if !token.can_elevate {
        return Err("当前 Windows 账户不是管理员，无法以管理员身份运行点声".into());
    }
    match run_with_consent(op, &sid, owner) {
        Ok(0) => {
            let exists = matches!(op, TaskOp::Create | TaskOp::Refresh);
            TASK_EXISTS.get_or_init(|| AtomicBool::new(exists)).store(exists, Ordering::SeqCst);
            Ok(())
        }
        Ok(code) => Err(helper_error(op, code)),
        Err(AdminError::Cancelled) => Err(if op == TaskOp::Refresh { CANCELLED_REFRESH.into() } else { CANCELLED.into() }),
        Err(AdminError::Failed(message)) => Err(message),
    }
}

const CANCELLED: &str = "已取消：没有获得管理员确认，设置未更改";
const CANCELLED_REFRESH: &str = "已取消管理员确认，点声继续以普通模式运行";

/// Whether [`change_task`] failed because the user said no at the UAC prompt.
pub fn cancelled(error: &str) -> bool { error == CANCELLED || error == CANCELLED_REFRESH }

/// For the settings page: whether DotVoice runs elevated, could, and what the task says.
pub fn status(smoke: bool) -> Value {
    let mut result = status_with(token(), smoke, || crate::protected::in_use(false), crate::protected::copy_status);
    let (connected, error) = crate::core_client::agent_status();
    result["agent_connected"] = json!(connected);
    result["agent_error"] = json!(error);
    result
}

/// Source hashing for update offers waits until the core has settled after startup.
pub fn refresh_status(core: &crate::core_client::CoreClient) -> Option<Value> {
    refresh_status_with(
        || (core.quitting.load(Ordering::SeqCst), core.ready.lock().unwrap().is_some()),
        Instant::now,
        || std::thread::sleep(Duration::from_millis(250)),
        || status(false),
    )
}

fn refresh_status_with(
    mut state: impl FnMut() -> (bool, bool),
    mut now: impl FnMut() -> Instant,
    mut wait: impl FnMut(),
    check: impl FnOnce() -> Value,
) -> Option<Value> {
    let mut ready_since = None;
    loop {
        let (quitting, ready) = state();
        if quitting { return None; }
        let current = now();
        if !ready { ready_since = None; }
        else if current.duration_since(*ready_since.get_or_insert(current)) >= Duration::from_secs(20) { return Some(check()); }
        wait();
    }
}

fn status_with(token: Token, smoke: bool, used: impl FnOnce() -> bool, check: impl FnOnce() -> Value) -> Value {
    let mut result = if smoke || !used() { json!({"task":"missing", "task_path":null,"protection":"none", "pin":"missing", "refresh_available":false, "ui_failed":false, "ui_error":null}) } else { check() };
    let base = json!({
        "elevated": token.elevated,
        "available": token.can_elevate && !smoke,
        "smoke": smoke,
    });
    if let (Some(result), Some(base)) = (result.as_object_mut(), base.as_object()) { result.extend(base.clone()); }
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn running_a_task_reuses_the_quick_gate_and_never_starts_old_or_unsafe_copies() {
        let valid = json!({"quick":true,"task_exists":true,"task_ours":true,"task_secure":true,"task_enabled":true,"pin_ok":true,"agent_capable":true,"agent_protocol":1});
        let mut runs = 0;
        start_agent_task_with(&valid, || { runs += 1; Ok(()) }).unwrap();
        assert_eq!(runs, 1, "one Quick result authorizes one /Run without another status query");
        for field in ["task_exists", "task_ours", "task_secure", "task_enabled", "pin_ok", "agent_capable", "agent_protocol"] {
            let mut invalid = valid.clone(); invalid.as_object_mut().unwrap().remove(field);
            assert!(start_agent_task_with(&invalid, || panic!("invalid {field} must not run a task")).is_err());
        }
        assert!(start_agent_task_with(&json!({"pin_ok":true,"legacy_task":true}), || panic!("an old WebView copy must not run")).is_err());
        assert!(start_agent_task_with(&valid, || Err(5)).unwrap_err().contains("代码 5"));
    }

    #[test]
    fn automatic_refresh_waits_twenty_continuously_ready_seconds_and_aborts_on_exit() {
        use std::cell::Cell;
        let start = Instant::now();
        let tick = Cell::new(0u64);
        let mut checks = 0;
        let result = refresh_status_with(
            || (false, tick.get() >= 2 && tick.get() != 10),
            || start + Duration::from_secs(tick.get()),
            || tick.set(tick.get() + 1),
            || { checks += 1; json!({"full_status":true}) },
        );
        assert_eq!(result, Some(json!({"full_status":true})));
        assert_eq!(tick.get(), 31, "a core restart resets the settling period");
        assert_eq!(checks, 1);

        tick.set(0);
        assert_eq!(refresh_status_with(
            || (tick.get() == 5, true),
            || start + Duration::from_secs(tick.get()),
            || tick.set(tick.get() + 1),
            || panic!("quitting must not start full Status"),
        ), None);
        assert_eq!(tick.get(), 5);
    }

    #[test]
    fn settings_status_skips_verification_when_elevation_is_unused() {
        for can_elevate in [false, true] {
            let mut checks = 0;
            let result = status_with(Token { elevated: false, can_elevate }, false, || false, || {
                checks += 1;
                json!({"task":"missing", "protection":"none"})
            });
            assert_eq!(checks, 0, "opening Settings must not start PowerShell or hash payloads");
            assert_eq!(result, json!({"task":"missing", "task_path":null, "protection":"none", "pin":"missing", "refresh_available":false, "ui_failed":false, "ui_error":null, "elevated":false, "available":can_elevate, "smoke":false}));
        }
        let result = status_with(Token { elevated: false, can_elevate: true }, false, || true, || json!({"task":"ours", "protection":"legacy"}));
        assert_eq!(result["task"], "ours", "used features retain full task/protection status");
        assert_eq!(result["protection"], "legacy");
        let smoke = status_with(Token { elevated: false, can_elevate: true }, true, || panic!("smoke must not query tasks"), || panic!("smoke must not verify"));
        assert_eq!(smoke["available"], false);
        assert_eq!(smoke["ui_failed"], false);
        assert_eq!(smoke["ui_error"], Value::Null);
    }

    #[test]
    fn only_the_users_own_no_at_the_uac_prompt_counts_as_declined() {
        assert!(cancelled(CANCELLED) && cancelled(CANCELLED_REFRESH));
        assert!(!cancelled("无法以普通权限请求新的管理员确认（Windows 错误 1346），设置未更改"));
        assert!(!cancelled("管理员副本操作失败：Windows 程序文件目录权限不安全，无法创建管理员副本。"));
    }

    #[test]
    fn a_linked_token_cannot_become_a_primary_token() {
        // Why start_medium uses the desktop shell's token: without SeTcbPrivilege (which the app never
        // holds, elevated or not) the linked token is an identification token that starts no process.
        use windows_sys::Win32::Security::{TokenLinkedToken, TOKEN_LINKED_TOKEN};
        unsafe {
            let mut own = null_mut();
            assert_ne!(OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut own), 0);
            let mut linked = TOKEN_LINKED_TOKEN { LinkedToken: null_mut() };
            let mut size = 0;
            let got = GetTokenInformation(own, TokenLinkedToken, &mut linked as *mut _ as *mut c_void, std::mem::size_of::<TOKEN_LINKED_TOKEN>() as u32, &mut size);
            CloseHandle(own);
            if got == 0 { return; } // no split token (UAC off): nothing to show
            let mut primary = null_mut();
            let duplicated = DuplicateTokenEx(linked.LinkedToken, TOKEN_QUERY | TOKEN_DUPLICATE | TOKEN_ASSIGN_PRIMARY, null(), SecurityImpersonation, TokenPrimary, &mut primary);
            let error = GetLastError();
            CloseHandle(linked.LinkedToken);
            if duplicated != 0 { CloseHandle(primary); }
            assert_eq!((duplicated, error), (0, 1346), "ERROR_BAD_IMPERSONATION_LEVEL");
        }
    }

    #[test]
    fn a_start_is_tried_again_until_it_works_or_its_time_is_up() {
        let (mut tries, began) = (0, Instant::now());
        let outcome = keep_trying(Duration::from_secs(5), Duration::from_millis(10), || { tries += 1; if tries < 4 { Err("not yet") } else { Ok(tries) } });
        assert_eq!(outcome, Ok(4));
        assert!(began.elapsed() < Duration::from_secs(2));
        let mut tries = 0;
        let outcome: Result<(), _> = keep_trying(Duration::from_millis(120), Duration::from_millis(30), || { tries += 1; Err(tries) });
        assert_eq!(outcome, Err(tries), "the last error is the one reported");
        assert!((3..=5).contains(&tries), "{tries}");
        assert_eq!(keep_trying(Duration::ZERO, Duration::from_secs(60), || Err::<(), _>("once")), Err("once"), "no time still means one try, and no nap");
    }

    /// The logon task of 2026-11-30 ran before Explorer had its desktop window. A desktop nobody
    /// ever sees stands for that moment: no shell window, no taskbar, until this test makes one.
    #[test]
    fn at_logon_the_missing_desktop_is_waited_for() {
        use windows_sys::Win32::System::LibraryLoader::{GetModuleHandleW, GetProcAddress};
        use windows_sys::Win32::System::StationsAndDesktops::{CloseDesktop, CreateDesktopW, GetThreadDesktop, SetThreadDesktop, HDESK};
        use windows_sys::Win32::System::Threading::GetCurrentThreadId;
        use windows_sys::Win32::UI::WindowsAndMessaging::{CreateWindowExW, DefWindowProcW, DestroyWindow, RegisterClassW, UnregisterClassW, WNDCLASSW};
        assert_eq!(wait_for_desktop(Duration::ZERO, Duration::from_secs(60)), Some(Duration::ZERO), "a desktop that is up is never waited for");
        let name = wide(&format!("dotvoice-test-{}", std::process::id()));
        let desktop = unsafe { CreateDesktopW(name.as_ptr(), null(), null(), 0, 0x1000_0000, null()) } as isize;
        if desktop == 0 { return; } // a session that may not make desktops
        let on_it = move |work: fn()| std::thread::spawn(move || {
            assert_ne!(unsafe { SetThreadDesktop(desktop as HDESK) }, 0);
            work();
        }).join().unwrap();
        on_it(|| {
            assert!(!shell_up() && !taskbar_up());
            // What ended every logon start up to 0.14.10: no desktop, so no token, at once.
            assert!(matches!(shell_token(), Err(AdminError::Failed(error)) if error.contains("没有找到")));
            let began = Instant::now();
            assert_eq!(wait_for_desktop(Duration::from_millis(500), Duration::ZERO), None);
            assert!(began.elapsed() >= Duration::from_millis(250) && began.elapsed() < Duration::from_secs(3), "{:?}", began.elapsed());
        });
        on_it(|| {
            // Explorer arriving 700 ms later: its desktop window, then its taskbar.
            let here = unsafe { GetThreadDesktop(GetCurrentThreadId()) } as isize;
            let (done, waiting) = std::sync::mpsc::channel::<()>();
            let explorer = std::thread::spawn(move || unsafe {
                assert_ne!(SetThreadDesktop(here as HDESK), 0);
                std::thread::sleep(Duration::from_millis(700));
                let user32 = GetModuleHandleW(wide("user32.dll").as_ptr());
                let set_shell: unsafe extern "system" fn(HWND) -> i32 = std::mem::transmute(GetProcAddress(user32, c"SetShellWindow".as_ptr().cast()).unwrap());
                let window = |class: &str| CreateWindowExW(0, wide(class).as_ptr(), null(), 0, 0, 0, 1, 1, null_mut(), null_mut(), null_mut(), null());
                let desktop = window("STATIC");
                assert!(!desktop.is_null() && set_shell(desktop) != 0);
                std::thread::sleep(Duration::from_millis(300));
                let name = wide("Shell_TrayWnd");
                let mut class: WNDCLASSW = std::mem::zeroed();
                class.lpfnWndProc = Some(DefWindowProcW);
                class.lpszClassName = name.as_ptr();
                assert_ne!(RegisterClassW(&class), 0);
                let taskbar = window("Shell_TrayWnd");
                assert!(!taskbar.is_null());
                let _ = waiting.recv_timeout(Duration::from_secs(30)); // the windows die with their thread
                DestroyWindow(taskbar);
                DestroyWindow(desktop);
                UnregisterClassW(name.as_ptr(), null_mut());
            });
            let waited = wait_for_desktop(Duration::from_secs(10), Duration::from_millis(50)).expect("the desktop came up");
            assert!(waited >= Duration::from_millis(950) && waited < Duration::from_secs(5), "desktop, taskbar, and a moment: {waited:?}");
            assert!(shell_up() && taskbar_up());
            drop(done);
            explorer.join().unwrap();
        });
        unsafe { CloseDesktop(desktop as HDESK); }
    }

    #[test]
    fn the_shell_token_is_this_accounts_own_non_elevated_primary_token() {
        use windows_sys::Win32::Security::{TokenType, TOKEN_TYPE};
        if unsafe { GetShellWindow() }.is_null() { return; } // no desktop (a service session)
        let token = shell_token().expect("the desktop shell's token");
        let mut kind: TOKEN_TYPE = 0;
        let mut size = 0u32;
        let typed = unsafe { GetTokenInformation(token, TokenType, &mut kind as *mut _ as *mut c_void, std::mem::size_of::<TOKEN_TYPE>() as u32, &mut size) };
        let (user, elevated) = (token_user_sid(token), token_elevated(token));
        assert!(medium_desktop_token(token), "the real shell token has Medium IL and this session");
        unsafe { CloseHandle(token); }
        assert!(typed != 0 && kind == TokenPrimary, "a primary token starts a process");
        assert!(user.is_some() && user == current_user_sid());
        assert_eq!(elevated, Some(false), "the UAC prompt must still appear");
    }

    #[test]
    fn task_presence_is_reused_across_startup_and_core_retries() {
        for present in [false, true] {
            let cache = OnceLock::new();
            let mut queries = 0;
            for _ in 0..5 {
                assert_eq!(cached_task_exists(&cache, || { queries += 1; present }), present);
            }
            assert_eq!(queries, 1, "setup, core creation, reconciliation and retries share one task query");
            cache.get().unwrap().store(!present, Ordering::SeqCst);
            assert_eq!(cached_task_exists(&cache, || panic!("a committed task change updates the cache")), !present);
        }
    }

    const SID: &str = "S-1-5-21-2817847997-3205930499-1521930722-1001";

    fn args(list: &[&str]) -> Vec<String> {
        list.iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn the_task_runs_this_exe_hidden_as_administrator_at_this_users_logon() {
        let exe = Path::new(r"C:\Users\张三 & Co\AppData\Local\Programs\DotVoice\DotVoice.exe");
        let xml = task_xml(exe, SID);
        assert!(xml.starts_with(r#"<?xml version="1.0" encoding="UTF-16"?>"#));
        assert!(xml.contains("<RunLevel>HighestAvailable</RunLevel>"));
        assert!(xml.contains("<LogonType>InteractiveToken</LogonType>"));
        assert_eq!(xml.matches(&format!("<UserId>{SID}</UserId>")).count(), 2, "trigger and principal: this user only");
        assert!(xml.contains(r"<Command>C:\Users\张三 &amp; Co\AppData\Local\Programs\DotVoice\DotVoice.exe</Command>"));
        assert!(xml.contains("<Arguments>--hidden --elevated-task</Arguments>"));
        assert!(xml.contains(r"<WorkingDirectory>C:\Users\张三 &amp; Co\AppData\Local\Programs\DotVoice</WorkingDirectory>"));
        assert!(xml.contains(r"<URI>\DotVoice (管理员)</URI>"));
        for setting in [
            "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>",
            "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>",
            "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>",
            "<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>",
            "<Priority>4</Priority>",
            "<StopOnIdleEnd>false</StopOnIdleEnd>",
        ] {
            assert!(xml.contains(setting), "missing {setting}");
        }
        assert!(!xml.contains(" & "), "every ampersand is escaped");
        // What schtasks /Query /XML prints back is recognised as ours.
        assert_eq!(task_command(&xml).as_deref(), Some(r"C:\Users\张三 & Co\AppData\Local\Programs\DotVoice\DotVoice.exe"));
        assert_eq!(classify(Some(&xml), exe), TaskState::Ours);
    }

    #[test]
    fn the_task_file_is_utf16_with_a_byte_order_mark() {
        let bytes = utf16_file("<a>点声</a>");
        assert_eq!(&bytes[..2], &[0xFF, 0xFE]);
        let units: Vec<u16> = bytes[2..].chunks_exact(2).map(|p| u16::from_le_bytes([p[0], p[1]])).collect();
        assert_eq!(String::from_utf16(&units).unwrap(), "<a>点声</a>");
        assert_eq!(decode_oem(&bytes), "<a>点声</a>");
    }

    #[test]
    fn a_queried_task_is_ours_only_for_this_exe() {
        let exe = Path::new(r"C:\Users\A\AppData\Local\Programs\DotVoice\DotVoice.exe");
        let printed = "<?xml version=\"1.0\" encoding=\"UTF-16\"?>\r\r\n<Task>\r\r\n  <Actions Context=\"Author\">\r\r\n    <Exec>\r\r\n      <Command>\"c:/users/a/appdata/local/programs/dotvoice/DOTVOICE.EXE\"</Command>\r\r\n      <Arguments>--hidden --elevated-task</Arguments>\r\r\n    </Exec>\r\r\n  </Actions>\r\r\n</Task>";
        assert_eq!(classify(Some(printed), exe), TaskState::Ours, "case, quotes and slashes do not matter");
        let moved = printed.replace("c:/users/a/appdata/local/programs/dotvoice", r"D:\Portable\DotVoice");
        assert_eq!(classify(Some(&moved), exe), TaskState::Other(r"D:\Portable\DotVoice/DOTVOICE.EXE".into()));
        assert_eq!(classify(None, exe), TaskState::Missing);
        assert_eq!(classify(Some("<Task><Command></Command></Task>"), exe), TaskState::Missing);
    }

    #[test]
    fn a_task_printed_through_a_lossy_code_page_is_still_ours() {
        // An English system (OEM 437) prints a Chinese user name as '?'.
        let lossy = |s: &str| s.chars().map(|c| if c.is_ascii() { c } else { '?' }).collect::<String>();
        let exe = Path::new(r"C:\Users\张三\AppData\Local\Programs\DotVoice\DotVoice.exe");
        let printed = lossy(&task_xml(exe, SID));
        let seen = r"C:\Users\??\AppData\Local\Programs\DotVoice\DotVoice.exe";
        assert_eq!(classify(Some(&printed), exe), TaskState::Other(seen.into()));
        assert_eq!(classify_printed(Some(&printed), exe, lossy), TaskState::Ours);
        // Another copy stays another copy, '?' or not.
        assert_eq!(classify_printed(Some(&printed), Path::new(r"D:\点声\DotVoice.exe"), lossy), TaskState::Other(seen.into()));
        let moved = lossy(&task_xml(Path::new(r"D:\Portable\DotVoice.exe"), SID));
        assert_eq!(classify_printed(Some(&moved), exe, lossy), TaskState::Other(r"D:\Portable\DotVoice.exe".into()));
        assert_eq!(classify_printed(None, exe, lossy), TaskState::Missing);
        // The real trip leaves an ASCII path as it is, in any OEM code page.
        let plain = r"C:\Program Files\DotVoice\DotVoice.exe";
        assert_eq!(oem_lossy(plain), plain);
    }

    #[test]
    fn no_elevate_disables_every_automatic_retry_for_the_process() {
        let recovery = args(&["DotVoice.exe", NO_ELEVATE, HIDDEN]);
        for _ in 0..5 {
            assert!(!automatic_elevation_allowed_with(&recovery));
        }
        assert!(automatic_elevation_allowed_with(args(&["DotVoice.exe"])));
        assert!(automatic_elevation_allowed_with(args(&["DotVoice.exe", "--no-elevate-other"])));
    }

    #[test]
    fn fallback_waits_for_the_real_old_process_to_exit() {
        assert!(!wait_for_exit(std::process::id(), Duration::ZERO), "a live old instance must keep its replacement waiting");
        assert!(wait_for_exit(0, Duration::ZERO), "an absent old instance permits recovery");
    }

    #[test]
    fn consent_and_admin_helpers_resolve_the_same_existing_source_exe() {
        let source = std::env::temp_dir().join(format!("dotvoice-consent-source-{}-{}", std::process::id(), now_secs()));
        std::fs::create_dir(&source).unwrap();
        let exe = source.join("DotVoice.exe");
        let missing = source_exe_with(Some(source.clone()), Path::is_file).unwrap_err();
        assert_eq!(missing, AdminError::Failed("找不到点声的普通安装副本，请先重新安装点声".into()));
        std::fs::write(&exe, b"source-path-test-only").unwrap();
        assert_eq!(source_exe_with(Some(source.clone()), Path::is_file).unwrap(), exe);
        assert!(source_exe_with(None, |_| panic!("no root: no path to inspect")).is_err());
        std::fs::remove_file(&exe).unwrap();
        std::fs::remove_dir(&source).unwrap();
        let embedded = include_str!("elevation.rs");
        let consent = embedded.split("fn run_with_consent(").nth(1).unwrap().split("/// Whether a token").next().unwrap();
        let admin = embedded.split("fn run_as_admin(").nth(1).unwrap().split("///").next().unwrap();
        assert!(consent.contains("let exe = source_exe()?;"));
        assert!(admin.contains("let exe = source_exe()?;"));
        assert!(!consent.contains("let exe = exe()"), "a protected-path consent helper deadlocks maintenance");
    }

    #[test]
    fn command_lines_round_trip() {
        assert_eq!(quote_arg("create"), "create");
        assert_eq!(quote_arg(""), "\"\"");
        assert_eq!(quote_arg(r"C:\Program Files\DotVoice"), r#""C:\Program Files\DotVoice""#);
        assert_eq!(quote_arg(r"C:\a b\"), r#""C:\a b\\""#, "a trailing backslash must not escape the quote");
        assert_eq!(quote_arg(r#"say "hi""#), r#""say \"hi\"""#);
        assert_eq!(helper_params(TaskOp::Create, SID), format!("--elevation-task create {SID}"));
        assert_eq!(helper_params(TaskOp::Delete, SID), format!("--elevation-task delete {SID}"));
        assert_eq!(relaunch_args(42, Relaunch::Normal), args(&["--relaunch", "42", "normal"]));
    }

    #[test]
    fn protected_and_per_user_instances_recognise_the_same_task() {
        let source = Path::new(r"C:\Users\A\AppData\Local\Programs\DotVoice\DotVoice.exe");
        let protected = Path::new(r"C:\Program Files\DotVoice\DotVoice.exe");
        assert_eq!(classify_installations(Some(&task_xml(protected, SID)), source, Some(protected), Some(source)), TaskState::Ours);
        assert_eq!(classify_installations(Some(&task_xml(source, SID)), protected, Some(protected), Some(source)), TaskState::Ours);
        assert!(matches!(classify_installations(Some(&task_xml(Path::new(r"C:\Unknown\DotVoice.exe"), SID)), source, Some(protected), Some(source)), TaskState::Other(_)));
    }

    #[test]
    fn an_elevated_relauncher_cannot_inherit_high_integrity_into_the_source_copy() {
        assert!(relaunch_uses_medium(true), "source executable must run with the linked medium token");
        assert!(!relaunch_uses_medium(false));
    }

    #[test]
    fn medium_relaunch_uses_the_linked_users_temp_instead_of_the_elevated_environment() {
        let linked = 42usize as HANDLE;
        let inherited = "TEMP=C:\\Program Files\\DotVoice\\Temp\0TMP=C:\\Program Files\\DotVoice\\Temp\0WEBVIEW2_USER_DATA_FOLDER=C:\\Program Files\\DotVoice\\WebView2\0\0";
        let user = "LOCALAPPDATA=C:\\Users\\张三\\AppData\\Local\0TEMP=C:\\Users\\张三\\AppData\\Local\\Temp\0TMP=D:\\UserTemp\0\0";
        let block = medium_environment(linked, |token, inherit| {
            assert_eq!(token, linked, "build the environment for the linked medium token");
            Ok(if inherit { inherited } else { user }.encode_utf16().collect())
        }).unwrap();
        assert_eq!(String::from_utf16(&block).unwrap(), user);
    }

    #[test]
    fn medium_relaunch_drops_webview_overrides_and_preserves_unicode_user_variables() {
        let user = "=C:=C:\\Users\\张三\0Path=C:\\Windows\\System32\0TEMP=D:\\张三\\Temp\0TMP=D:\\张三\\Temp\0WEBVIEW2_BROWSER_EXECUTABLE_FOLDER=C:\\Program Files\\EdgeWebView\0webview2_user_data_folder=C:\\Program Files\\DotVoice\\WebView2\0WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--user-data-dir=protected\0\0";
        let block = medium_environment(null_mut(), |_, _| Ok(user.encode_utf16().collect())).unwrap();
        let expected = "=C:=C:\\Users\\张三\0Path=C:\\Windows\\System32\0TEMP=D:\\张三\\Temp\0TMP=D:\\张三\\Temp\0\0";
        assert_eq!(String::from_utf16(&block).unwrap(), expected);
        assert!(medium_environment(null_mut(), |_, _| Err(AdminError::Failed("mock error".into()))).is_err());
        assert_eq!(medium_environment(null_mut(), |_, _| Ok(vec![0, 0])).unwrap(), vec![0, 0]);
    }

    #[test]
    fn refresh_and_medium_consent_helpers_have_explicit_operations() {
        assert_eq!(parse_helper(&args(&["DotVoice.exe", HELPER, "refresh", SID])), Some(Helper::Task(TaskOp::Refresh, SID.into())));
        assert_eq!(parse_helper(&args(&["DotVoice.exe", CONSENT, "refresh", SID])), Some(Helper::Consent(TaskOp::Refresh, SID.into(), 0)));
        assert_eq!(parse_helper(&args(&["DotVoice.exe", CONSENT, "create", SID, "132456"])), Some(Helper::Consent(TaskOp::Create, SID.into(), 132456)));
        assert_eq!(parse_helper(&args(&["DotVoice.exe", CONSENT, "create", SID, "not-a-window"])), Some(Helper::Consent(TaskOp::Create, SID.into(), 0)));
        assert_eq!(parse_helper(&args(&["DotVoice.exe", CONSENT, "remove-all", SID])), None);
        assert_eq!(parse_helper(&args(&["DotVoice.exe", HELPER, "uninstall", SID])), Some(Helper::Task(TaskOp::Uninstall, SID.into())));
    }

    #[test]
    fn helper_runs_are_recognised_and_anything_else_is_a_normal_start() {
        let exe = "DotVoice.exe";
        assert_eq!(parse_helper(&args(&[exe, "--elevation-task", "create", SID])), Some(Helper::Task(TaskOp::Create, SID.into())));
        assert_eq!(parse_helper(&args(&[exe, "--elevation-task", "delete", SID])), Some(Helper::Task(TaskOp::Delete, SID.into())));
        assert_eq!(parse_helper(&args(&[exe, "--relaunch", "1234", "normal"])), Some(Helper::Relaunch(1234, Relaunch::Normal)));
        for bad in [
            vec![exe],
            vec![exe, "--hidden"],
            vec![exe, "--elevation-task", "create"],
            vec![exe, "--elevation-task", "format", SID],
            vec![exe, "--elevation-task", "create", "Administrator"],
            vec![exe, "--relaunch", "0", "task"],
            vec![exe, "--relaunch", "abc", "task"],
            vec![exe, "--relaunch", "12", "now"],
        ] {
            assert_eq!(parse_helper(&args(&bad)), None, "{bad:?}");
        }
    }

    #[test]
    fn helper_failures_read_as_sentences() {
        assert!(helper_error(TaskOp::Create, EXIT_OTHER_ACCOUNT as u32).contains("另一个 Windows 账户"));
        assert!(helper_error(TaskOp::Create, (EXIT_SCHTASKS + 1) as u32).contains("无法登记计划任务「DotVoice (管理员)」（schtasks 返回 1）"));
        assert!(helper_error(TaskOp::Delete, (EXIT_SCHTASKS + 1) as u32).contains("无法删除"));
        assert!(helper_error(TaskOp::Create, 7).contains("代码 7"));
    }
}
