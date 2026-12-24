//! The only cross-integrity transport. Process handles stay open until remote exit is proved.

use serde_json::{json, Value};
use std::fs::File;
use std::os::windows::io::{AsRawHandle, FromRawHandle};
use std::path::{Path, PathBuf};
use std::ptr::{null, null_mut};
use std::sync::Arc;
use std::time::{Duration, Instant};
use windows_sys::Win32::Foundation::*;
use windows_sys::Win32::Security::Authorization::{ConvertSidToStringSidW, ConvertStringSecurityDescriptorToSecurityDescriptorW};
use windows_sys::Win32::Security::*;
use windows_sys::Win32::Storage::FileSystem::*;
use windows_sys::Win32::System::Pipes::*;
use windows_sys::Win32::System::Threading::*;
use windows_sys::Win32::System::IO::{CancelIoEx, GetOverlappedResult, IO_STATUS_BLOCK, OVERLAPPED};
use windows_sys::Wdk::Foundation::OBJECT_ATTRIBUTES;
use windows_sys::Wdk::Storage::FileSystem::NtCreateFile;

pub const PROTOCOL: u64 = 1;
pub const MAX_LINE: usize = 1 << 20;
pub const VERSION_MISMATCH: &str = "管理员组件版本不一致，点声已使用普通模式，请重新加固。";
const CLIENT_RIGHTS: u32 = FILE_READ_DATA | FILE_WRITE_DATA | SYNCHRONIZE;

/// CreateFileW implicitly adds FILE_READ_ATTRIBUTES, which the deliberately minimal
/// logon ACE does not grant. NtCreateFile keeps the requested rights exact and opens an
/// asynchronous handle so every client read/write can be cancelled at its deadline.
fn open_client(name: &str) -> Result<File,u32> {
    let mut name=wide(&name.replacen(r"\\.\",r"\??\",1));
    let mut text=UNICODE_STRING {Length:((name.len()-1)*2) as u16,MaximumLength:(name.len()*2) as u16,Buffer:name.as_mut_ptr()};
    let mut qos=SECURITY_QUALITY_OF_SERVICE {Length:std::mem::size_of::<SECURITY_QUALITY_OF_SERVICE>() as u32,ImpersonationLevel:SecurityIdentification,ContextTrackingMode:0,EffectiveOnly:1};
    let attributes=OBJECT_ATTRIBUTES {Length:std::mem::size_of::<OBJECT_ATTRIBUTES>() as u32,RootDirectory:null_mut(),ObjectName:&mut text,Attributes:0x40,SecurityDescriptor:null_mut(),SecurityQualityOfService:(&mut qos as *mut SECURITY_QUALITY_OF_SERVICE).cast()};
    let mut status:IO_STATUS_BLOCK=unsafe {std::mem::zeroed()};
    let mut handle=null_mut();
    let mut result=unsafe {NtCreateFile(&mut handle,CLIENT_RIGHTS,&attributes,&mut status,null(),0,0,1,0,null(),0)};
    if result==0x103 {
        unsafe {
            if WaitForSingleObject(handle,5000)!=WAIT_OBJECT_0 {
                CancelIoEx(handle,null());WaitForSingleObject(handle,INFINITE);CloseHandle(handle);
                return Err(ERROR_TIMEOUT);
            }
            result=status.Anonymous.Status;
        }
    }
    if result<0 {Err(unsafe {RtlNtStatusToDosError(result)})} else {Ok(unsafe {File::from_raw_handle(handle)})}
}

pub(crate) fn wide(text: &str) -> Vec<u16> { text.encode_utf16().chain(Some(0)).collect() }
fn win_error(context: &str) -> String { format!("{context}（Windows 错误 {}）", unsafe { GetLastError() }) }

pub(crate) struct Handle(pub HANDLE);
unsafe impl Send for Handle {}
unsafe impl Sync for Handle {}
impl Drop for Handle { fn drop(&mut self) { unsafe { CloseHandle(self.0); } } }

#[derive(Clone, Debug, PartialEq)]
pub(crate) struct Identity {
    pub user: String,
    pub logon: String,
    pub session: u32,
    pub integrity: u32,
    pub elevated: bool,
}

fn token_bytes(token: HANDLE, class: TOKEN_INFORMATION_CLASS) -> Result<Vec<usize>, String> {
    let mut size = 0;
    unsafe { GetTokenInformation(token, class, null_mut(), 0, &mut size); }
    if size == 0 || size > 65536 { return Err("无法读取进程令牌".into()); }
    let mut buffer = vec![0usize; (size as usize + std::mem::size_of::<usize>() - 1) / std::mem::size_of::<usize>()];
    if unsafe { GetTokenInformation(token, class, buffer.as_mut_ptr().cast(), size, &mut size) } == 0 {
        return Err(win_error("无法读取进程令牌"));
    }
    Ok(buffer)
}

fn sid_text(sid: PSID) -> Result<String, String> {
    unsafe {
        if IsValidSid(sid) == 0 { return Err("进程 SID 无效".into()); }
        let mut text = null_mut();
        if ConvertSidToStringSidW(sid, &mut text) == 0 { return Err(win_error("无法读取进程 SID")); }
        let mut len = 0;
        while *text.add(len) != 0 { len += 1; }
        let result = String::from_utf16_lossy(std::slice::from_raw_parts(text, len));
        LocalFree(text.cast());
        Ok(result)
    }
}

fn identity(process: HANDLE) -> Result<Identity, String> {
    unsafe {
        let mut raw = null_mut();
        if OpenProcessToken(process, TOKEN_QUERY, &mut raw) == 0 { return Err(win_error("无法验证进程令牌")); }
        let token = Handle(raw);
        let user = token_bytes(token.0, TokenUser)?;
        let user = sid_text((*(user.as_ptr().cast::<TOKEN_USER>())).User.Sid)?;
        let logon = token_bytes(token.0, TokenLogonSid)?;
        let groups = &*(logon.as_ptr().cast::<TOKEN_GROUPS>());
        if groups.GroupCount != 1 { return Err("无法验证桌面登录 SID".into()); }
        let logon = sid_text(groups.Groups[0].Sid)?;
        let session = token_bytes(token.0, TokenSessionId)?;
        let session = *session.as_ptr().cast::<u32>();
        let level = token_bytes(token.0, TokenIntegrityLevel)?;
        let sid = (*(level.as_ptr().cast::<TOKEN_MANDATORY_LABEL>())).Label.Sid;
        if IsValidSid(sid) == 0 || *GetSidSubAuthorityCount(sid) == 0 { return Err("无法验证完整性级别".into()); }
        let integrity = *GetSidSubAuthority(sid, (*GetSidSubAuthorityCount(sid) - 1) as u32);
        let elevated = token_bytes(token.0, TokenElevation)?;
        let elevated = (*(elevated.as_ptr().cast::<TOKEN_ELEVATION>())).TokenIsElevated != 0;
        Ok(Identity { user, logon, session, integrity, elevated })
    }
}

pub(crate) fn own_identity() -> Result<Identity, String> { identity(unsafe { GetCurrentProcess() }) }

fn same_desktop(own: &Identity, peer: &Identity) -> bool {
    own.user.eq_ignore_ascii_case(&peer.user) && own.logon == peer.logon && own.session == peer.session && peer.session != 0
}

pub(crate) fn pipe_name(own: &Identity) -> String { format!(r"\\.\pipe\DotVoice.Agent.v1.{}.{}", own.user, own.session) }

/// No GENERIC_WRITE: that right also grants FILE_CREATE_PIPE_INSTANCE on a pipe.
fn descriptor(owner: &str, logon: &str) -> String {
    format!("O:{owner}G:BAD:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;0x100003;;;{logon})S:(ML;;NW;;;ME)")
}

fn create(name: &str, sddl: &str) -> Result<File, String> {
    unsafe {
        let mut sd = null_mut();
        if ConvertStringSecurityDescriptorToSecurityDescriptorW(wide(sddl).as_ptr(), 1, &mut sd, null_mut()) == 0 {
            return Err(win_error("无法创建管理员管道安全描述符"));
        }
        let attributes = SECURITY_ATTRIBUTES { nLength: std::mem::size_of::<SECURITY_ATTRIBUTES>() as u32, lpSecurityDescriptor: sd, bInheritHandle: 0 };
        // Asynchronous (as the client's handle is): the agent waits for a request and writes the
        // core's output at the same time, without polling (0.14.14).
        let pipe = CreateNamedPipeW(wide(name).as_ptr(), PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE | FILE_FLAG_OVERLAPPED,
            PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS, 1, 65536, 65536, 1000, &attributes);
        let error = GetLastError();
        LocalFree(sd);
        if pipe == INVALID_HANDLE_VALUE { return Err(format!("无法独占管理员管道（Windows 错误 {error}），未启动管理员核心")); }
        Ok(File::from_raw_handle(pipe))
    }
}

pub(crate) struct Server { pub file: File, own: Identity }
/// accept(): nobody connected in that time.
pub const NOT_CONNECTED: &str = "等待普通权限界面连接超时";

impl Server {
    pub fn create(own: Identity) -> Result<Self, String> {
        let file = create(&pipe_name(&own), &descriptor("BA", &own.logon))?;
        Ok(Self { file, own })
    }

    pub fn accept(&self, timeout: Duration) -> Result<Arc<Peer>, String> {
        wait_for_client(&self.file, Instant::now() + timeout)?;
        let mut pid = 0;
        if unsafe { GetNamedPipeClientProcessId(self.file.as_raw_handle(), &mut pid) } == 0 { return Err(win_error("无法验证界面进程")); }
        let peer = Peer::open(pid)?;
        if !same_desktop(&self.own, &peer.identity) || peer.identity.elevated || peer.identity.integrity != 0x2000 {
            return Err("管理员管道拒绝了不匹配的界面令牌".into());
        }
        let source = crate::protected::source_root().ok_or("找不到普通安装目录")?.join("DotVoice.exe");
        if !same_image(&peer.image, &source) { return Err("管理员管道只接受普通安装目录的点声界面".into()); }
        peer.confirm()?;
        Ok(Arc::new(peer))
    }
}

/// Waits for a client on the one pipe instance. A client that connected and closed again before it
/// was accepted (an interface that gave up while the agent still waited for the desktop) leaves the
/// instance in ERROR_NO_DATA, and until it is disconnected every later client gets ERROR_PIPE_BUSY:
/// 0.14.12 kept waiting on it, so the interface's retries and `--agent-stop` could not reach the
/// agent until its wait ran out.
fn wait_for_client(pipe: &File, until: Instant) -> Result<(), String> {
    loop {
        match unsafe { connect_client(pipe, until.saturating_duration_since(Instant::now())) } {
            0 | ERROR_PIPE_CONNECTED => return Ok(()),
            // Came and went: free the instance, and listen again.
            ERROR_NO_DATA | ERROR_BROKEN_PIPE => unsafe { DisconnectNamedPipe(pipe.as_raw_handle()); },
            ERROR_OPERATION_ABORTED => {}   // nobody in that time
            error => return Err(format!("管理员管道连接失败（Windows 错误 {error}）")),
        }
        if Instant::now() >= until { return Err(NOT_CONNECTED.into()); }
    }
}

/// One wait for a client on an asynchronous pipe; the Windows error, 0 when one connected - also one
/// that did just as the wait was given up.
unsafe fn connect_client(pipe: &File, timeout: Duration) -> u32 {
    let event = Handle(CreateEventW(null(), 1, 0, null()));
    if event.0.is_null() { return GetLastError(); }
    let mut operation: OVERLAPPED = std::mem::zeroed(); operation.hEvent = event.0;
    if ConnectNamedPipe(pipe.as_raw_handle(), &mut operation) != 0 { return 0; }
    let error = GetLastError();
    if error != ERROR_IO_PENDING { return error; }
    if WaitForSingleObject(event.0, wait_millis(timeout)) != WAIT_OBJECT_0 {
        CancelIoEx(pipe.as_raw_handle(), &operation);
    }
    // Only once Windows has confirmed the end may `operation` go away (as in transfer).
    let mut transferred = 0;
    if GetOverlappedResult(pipe.as_raw_handle(), &operation, &mut transferred, 1) != 0 { 0 } else { GetLastError() }
}

fn wait_millis(timeout: Duration) -> u32 { timeout.as_millis().min(u32::MAX as u128 - 1) as u32 }

fn same_image(actual: &Path, expected: &Path) -> bool {
    // Both paths come from Windows, never from a pipe request. Canonicalization also rejects
    // an absent image; no-reparse validation for the protected one is performed separately.
    matches!((actual.canonicalize(), expected.canonicalize()), (Ok(a), Ok(b)) if a.to_string_lossy().eq_ignore_ascii_case(&b.to_string_lossy()))
}

pub struct Peer { handle: Handle, pid: u32, birth: u64, image: PathBuf, identity: Identity }
impl Peer {
    fn open(pid: u32) -> Result<Self, String> {
        let raw = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SYNCHRONIZE, 0, pid) };
        if raw.is_null() { return Err(win_error("无法打开管道对端进程")); }
        let handle = Handle(raw);
        let birth = process_birth(handle.0)?;
        let mut image = vec![0u16; 32768];
        let mut size = image.len() as u32;
        if unsafe { QueryFullProcessImageNameW(handle.0, 0, image.as_mut_ptr(), &mut size) } == 0 { return Err(win_error("无法验证管道对端映像")); }
        let image = PathBuf::from(String::from_utf16_lossy(&image[..size as usize]));
        let identity = identity(handle.0)?;
        Ok(Self { handle, pid, birth, image, identity })
    }
    fn confirm(&self) -> Result<(), String> {
        if self.exited() || process_birth(self.handle.0)? != self.birth { Err("管道对端进程已更换或退出".into()) } else { Ok(()) }
    }
    pub fn pid(&self) -> u32 { self.pid }
    pub fn exited(&self) -> bool { self.wait_exit(Duration::ZERO) }
    pub fn wait_exit(&self, timeout: Duration) -> bool {
        unsafe { WaitForSingleObject(self.handle.0, timeout.as_millis().min(u32::MAX as u128 - 1) as u32) == WAIT_OBJECT_0 }
    }
}

fn process_birth(process: HANDLE) -> Result<u64, String> {
    unsafe {
        let mut created: FILETIME = std::mem::zeroed();
        let mut exited: FILETIME = std::mem::zeroed();
        let mut kernel: FILETIME = std::mem::zeroed();
        let mut user: FILETIME = std::mem::zeroed();
        if GetProcessTimes(process, &mut created, &mut exited, &mut kernel, &mut user) == 0 { return Err(win_error("无法验证管道进程创建时间")); }
        Ok(((created.dwHighDateTime as u64) << 32) | created.dwLowDateTime as u64)
    }
}

pub struct Connection { pub reader: File, pub writer: File, pub peer: Arc<Peer> }
impl Connection {
    pub fn handshake(&mut self, version: &str, local_core_stopped: bool) -> Result<u32, String> {
        write_frame(&mut self.writer, &json!({"agent":"hello","app_version":version,"agent_protocol":PROTOCOL,"local_core_stopped":local_core_stopped}))?;
        let reply = read_frame(&mut self.reader, Duration::from_secs(15))?;
        validate_hello(&reply, version, false)?;
        let pid = reply["core_pid"].as_u64().filter(|pid| *pid > 0 && *pid <= u32::MAX as u64).ok_or("管理员核心未启动")?;
        Ok(pid as u32)
    }

    pub fn stop_only(&mut self, version: &str, token: &str) -> Result<(), String> {
        write_frame(&mut self.writer, &json!({"agent":"stop","app_version":version,"agent_protocol":PROTOCOL,"token":token}))?;
        let reply = read_frame(&mut self.reader, Duration::from_secs(15))?;
        if reply["agent"] != "stopped" || reply["core_exited"] != true { return Err("管理员核心未确认退出".into()); }
        Ok(())
    }
}

pub fn connect(timeout: Duration) -> Result<Connection, String> {
    connect_with(timeout, |image, user| crate::protected::verify_agent_exe(image, user).map(|_| ()))
}

/// `verify` checks the server's image. The UI passes a check against the Status it took
/// a moment before (pins, ACLs, task), instead of hashing every file a second time.
pub fn connect_with(timeout: Duration, verify: impl Fn(&Path, &str) -> Result<(), String>) -> Result<Connection, String> {
    let own = own_identity()?;
    let name = pipe_name(&own);
    let until = Instant::now() + timeout;
    let file = loop {
        let error=match open_client(&name) {Ok(file)=>break file,Err(error)=>error};
        if !matches!(error, ERROR_PIPE_BUSY | ERROR_FILE_NOT_FOUND) || Instant::now() >= until { return Err(format!("无法连接管理员核心（Windows 错误 {error}）")); }
        std::thread::sleep(Duration::from_millis(30));
    };
    let mut pid = 0;
    if unsafe { GetNamedPipeServerProcessId(file.as_raw_handle(), &mut pid) } == 0 { return Err(win_error("无法验证管理员代理")); }
    let peer = Peer::open(pid)?;
    if !same_desktop(&own, &peer.identity) || !peer.identity.elevated || peer.identity.integrity < 0x3000 {
        return Err("管理员代理的用户、登录会话或权限不匹配".into());
    }
    verify(&peer.image, &own.user)?;
    peer.confirm()?;
    let writer = file.try_clone().map_err(|e| e.to_string())?;
    Ok(Connection { reader: file, writer, peer: Arc::new(peer) })
}

pub(crate) fn validate_hello(message: &Value, version: &str, from_ui: bool) -> Result<(), String> {
    if message["agent"] != "hello" || message["app_version"] != version || message["agent_protocol"].as_u64() != Some(PROTOCOL) {
        return Err(VERSION_MISMATCH.into());
    }
    if from_ui && message["local_core_stopped"] != true { return Err("普通核心尚未确认退出，未启动管理员核心".into()); }
    Ok(())
}

pub(crate) fn write_frame(file: &mut File, message: &Value) -> Result<(), String> {
    write_frame_with_timeout(file,message,Duration::from_secs(10))
}

pub(crate) fn write_frame_with_timeout(file:&mut File,message:&Value,timeout:Duration)->Result<(),String> {
    let mut line = serde_json::to_vec(message).map_err(|e| e.to_string())?;
    if line.len() > MAX_LINE { return Err("管理员管道帧超过 1 MB".into()); }
    line.push(b'\n');
    let until=Instant::now()+timeout;
    let mut sent=0;
    while sent<line.len() {
        match transfer(file,&mut line[sent..],true,until.saturating_duration_since(Instant::now())) {
            Ok(0)=>{},
            Ok(count)=>{sent+=count;continue;},
            Err(error) if error.kind()==std::io::ErrorKind::WouldBlock=>{},
            Err(error)=>return Err(error.to_string()),
        }
        if Instant::now()>=until {return Err("管理员管道写入超时".into());}
        std::thread::sleep(Duration::from_millis(5));
    }
    Ok(())
}

/// Pending operations retain their buffer/OVERLAPPED until Windows confirms completion,
/// including after cancellation. Both ends of the agent's pipe are asynchronous; the core's own
/// (anonymous) stdin uses PIPE_NOWAIT. Neither direction can block in WriteFile on a full pipe.
fn transfer(file:&File,bytes:&mut [u8],writing:bool,timeout:Duration)->std::io::Result<usize> {
    unsafe {
        let event=Handle(CreateEventW(null(),1,0,null()));
        if event.0.is_null() {return Err(std::io::Error::last_os_error());}
        let mut operation:OVERLAPPED=std::mem::zeroed();operation.hEvent=event.0;
        let mut transferred=0;
        let ok=if writing {WriteFile(file.as_raw_handle(),bytes.as_ptr(),bytes.len() as u32,&mut transferred,&mut operation)}
            else {ReadFile(file.as_raw_handle(),bytes.as_mut_ptr(),bytes.len() as u32,&mut transferred,&mut operation)};
        if ok!=0 {return Ok(transferred as usize);}
        let error=GetLastError();
        if error!=ERROR_IO_PENDING {return Err(std::io::Error::from_raw_os_error(error as i32));}
        if WaitForSingleObject(event.0,wait_millis(timeout))!=WAIT_OBJECT_0 {
            CancelIoEx(file.as_raw_handle(),&operation);
            // CancelIoEx is a request, not a completion proof. Only after this wait may
            // the stack buffer and OVERLAPPED go away. Finished all the same - the last moment's
            // bytes: they were taken off (or put on) the pipe and count.
            if GetOverlappedResult(file.as_raw_handle(),&operation,&mut transferred,1)!=0 {return Ok(transferred as usize);}
            return Err(std::io::Error::new(std::io::ErrorKind::TimedOut,if writing {"管理员管道写入超时"} else {"管理员管道读取超时"}));
        }
        if GetOverlappedResult(file.as_raw_handle(),&operation,&mut transferred,0)==0 {return Err(std::io::Error::last_os_error());}
        Ok(transferred as usize)
    }
}

/// One frame within `timeout`: no blocked OS read can outlive the handshake/accept timeout.
pub(crate) fn read_frame(file: &mut File, timeout: Duration) -> Result<Value, String> {
    let until = Instant::now() + timeout;
    let mut line = Vec::new();
    loop {
        if let Some(message) = next_frame(file, &mut line, until.saturating_duration_since(Instant::now()))? { return Ok(message); }
        if Instant::now() >= until { return Err("管理员管道响应超时".into()); }
    }
}

/// The next frame, slept for until it comes: the thread wakes with its first byte. None after `quiet`
/// without one. Up to 0.14.13 both ends looked every 8-20 ms, 120 times a second all day, and a
/// message waited up to that long; now it is taken at once and an idle DotVoice does nothing.
pub(crate) fn next_frame(file: &mut File, line: &mut Vec<u8>, quiet: Duration) -> Result<Option<Value>, String> {
    if let Some(message) = try_read_frame(file, line)? { return Ok(Some(message)); }
    let mut first = [0u8; 1];
    match transfer(file, &mut first, false, quiet) {
        Ok(0) => return Ok(None),
        Ok(_) => {}
        Err(error) if error.kind() == std::io::ErrorKind::TimedOut => return Ok(None),
        Err(error) => return Err(format!("管理员管道已断开：{error}")),
    }
    if line.len() >= MAX_LINE && first[0] != b'\n' { return Err("管理员管道帧超过 1 MB".into()); }
    line.push(first[0]);
    if first[0] == b'\n' { return complete(line).map(Some); }
    try_read_frame(file, line)
}

/// The frame in `line`, its newline read. `line` starts over.
fn complete(line: &mut Vec<u8>) -> Result<Value, String> {
    let result = serde_json::from_slice(&line[..line.len() - 1]).map_err(|_| "管理员管道收到无效 JSON".to_string());
    line.clear();
    result
}

/// Poll one frame, retaining partial input across polls and never consuming the next frame. None
/// only once nothing more waits: a caller sleeps after it, and a long reply (the notes list) taken
/// 8 KB per sleep needed a second or two.
pub(crate) fn try_read_frame(file: &mut File, line: &mut Vec<u8>) -> Result<Option<Value>, String> {
    let mut chunk = [0u8;8192];
    loop {
        let mut peeked = 0;
        if unsafe { PeekNamedPipe(file.as_raw_handle(),chunk.as_mut_ptr().cast(),chunk.len() as u32,&mut peeked,null_mut(),null_mut()) } == 0 {return Err(win_error("管理员管道已断开"));}
        if peeked == 0 {return Ok(None);}
        let newline=chunk[..peeked as usize].iter().position(|byte|*byte==b'\n');
        let count=newline.map(|at|at+1).unwrap_or(peeked as usize);
        if line.len()+count-newline.is_some() as usize>MAX_LINE {return Err("管理员管道帧超过 1 MB".into());}
        let read=transfer(file,&mut chunk[..count],false,Duration::from_secs(1)).map_err(|e|e.to_string())?;
        if read!=count {return Err("管理员管道读取不完整".into());}
        line.extend_from_slice(&chunk[..count]);
        if newline.is_some() {return complete(line).map(Some);}
    }
}

/// Both ends of a real pipe of the agent's kind, connected, at ordinary integrity (server, client).
#[cfg(test)]
pub(crate) fn connected_pair(tag: &str) -> (File, File) {
    let own = own_identity().unwrap();
    let name = format!(r"\\.\pipe\DotVoice.Agent.Test.{tag}.{}", std::process::id());
    let server = create(&name, &descriptor(&own.user, &own.logon)).unwrap();
    let client = open_client(&name).unwrap();
    wait_for_client(&server, Instant::now() + Duration::from_secs(2)).unwrap();
    (server, client)
}

#[cfg(test)]
mod tests {
    use super::*;
    use windows_sys::Win32::Security::Authorization::{GetSecurityInfo, ConvertSecurityDescriptorToStringSecurityDescriptorW, SE_KERNEL_OBJECT};

    #[test]
    fn hello_rejects_old_versions_protocols_and_a_live_local_core() {
        let valid = json!({"agent":"hello","app_version":"0.14.x","agent_protocol":1,"local_core_stopped":true});
        assert!(validate_hello(&valid, "0.14.x", true).is_ok());
        assert_eq!(validate_hello(&valid, "0.14.y", true).unwrap_err(), VERSION_MISMATCH);
        let mut invalid = valid.clone(); invalid["agent_protocol"] = json!(2);
        assert!(validate_hello(&invalid, "0.14.x", true).is_err());
        let mut invalid = valid; invalid["local_core_stopped"] = json!(false);
        assert!(validate_hello(&invalid, "0.14.x", true).is_err());
    }

    #[test]
    fn desktop_identity_requires_user_logon_session_and_medium_client() {
        let own = Identity { user:"S-1-5-21-1".into(),logon:"S-1-5-5-1-2".into(),session:2,integrity:0x3000,elevated:true };
        let mut other = own.clone(); other.integrity=0x2000; other.elevated=false;
        assert!(same_desktop(&own,&other));
        other.logon.push('1'); assert!(!same_desktop(&own,&other));
        other=own.clone(); other.session=3; assert!(!same_desktop(&own,&other));
        other=own.clone(); other.user.push('1'); assert!(!same_desktop(&own,&other));
        let sddl=descriptor("BA",&own.logon);
        assert!(sddl.contains("D:P")); assert!(sddl.contains("0x100003")); assert!(!sddl.contains("GW")); assert!(sddl.contains("S:(ML;;NW;;;ME)"));
    }

    #[test]
    fn real_medium_pipe_connects_and_reads_back_its_descriptor_without_uac() {
        let own=own_identity().unwrap();
        assert_eq!(own.integrity,0x2000,"run this real boundary test at ordinary desktop integrity");
        let name=format!(r"\\.\pipe\DotVoice.Agent.Test.{}.{}",std::process::id(),own.session);
        // A medium caller cannot set Administrators as owner. Only this test changes the
        // owner to its own SID; production always uses BA and requires an elevated token.
        let server=create(&name,&descriptor(&own.user,&own.logon)).unwrap();
        assert!(create(&name,&descriptor(&own.user,&own.logon)).is_err(),"first-instance squatting fails closed");
        // The Win32 helper really requests READ_ATTRIBUTES beyond CLIENT_RIGHTS.
        let win32=unsafe {CreateFileW(wide(&name).as_ptr(),CLIENT_RIGHTS,0,null(),OPEN_EXISTING,0,null_mut())};
        assert_eq!(win32,INVALID_HANDLE_VALUE);
        assert_eq!(unsafe {GetLastError()},ERROR_ACCESS_DENIED);
        let mut client=open_client(&name).unwrap();
        let mut server=server;
        wait_for_client(&server,Instant::now()+Duration::from_secs(2)).unwrap();
        let mut server_pid=0;
        assert_ne!(unsafe {GetNamedPipeServerProcessId(client.as_raw_handle(),&mut server_pid)},0);
        assert_eq!(server_pid,std::process::id());
        assert!(write_frame(&mut client,&json!({"data":"x".repeat(MAX_LINE)})).is_err(),"overlong outbound frame is rejected before writing");
        write_frame(&mut client,&json!({"test":"普通权限"})).unwrap();
        assert_eq!(read_frame(&mut server,Duration::from_secs(2)).unwrap()["test"],"普通权限");
        write_frame(&mut server,&json!({"ok":true})).unwrap();
        assert_eq!(read_frame(&mut client,Duration::from_secs(2)).unwrap()["ok"],true);
        unsafe {
            let mut sd=null_mut();
            assert_eq!(GetSecurityInfo(server.as_raw_handle(),SE_KERNEL_OBJECT,OWNER_SECURITY_INFORMATION|DACL_SECURITY_INFORMATION|LABEL_SECURITY_INFORMATION,null_mut(),null_mut(),null_mut(),null_mut(),&mut sd),0);
            let mut text=null_mut();
            assert_ne!(ConvertSecurityDescriptorToStringSecurityDescriptorW(sd,1,OWNER_SECURITY_INFORMATION|DACL_SECURITY_INFORMATION|LABEL_SECURITY_INFORMATION,&mut text,null_mut()),0);
            let mut len=0; while *text.add(len)!=0 {len+=1;}
            let sddl=String::from_utf16_lossy(std::slice::from_raw_parts(text,len));
            LocalFree(text.cast()); LocalFree(sd);
            assert!(sddl.contains("D:P"),"{sddl}"); assert!(sddl.contains("0x100003"),"{sddl}"); assert!(sddl.contains("(ML;;NW;;;ME)"),"{sddl}");
            assert!(!sddl.contains("GW"),"{sddl}");
        }
        let started=Instant::now();
        let error=write_frame_with_timeout(&mut client,&json!({"data":"x".repeat(200_000)}),Duration::from_millis(120)).unwrap_err();
        assert!(error.contains("超时"),"{error}");
        assert!(started.elapsed()<Duration::from_secs(2),"a full async client pipe must be cancelled");
    }

    #[test]
    fn a_client_that_left_before_it_was_accepted_does_not_lock_out_the_next() {
        let own=own_identity().unwrap();
        let name=format!(r"\\.\pipe\DotVoice.Agent.Test.Gone.{}",std::process::id());
        let server=create(&name,&descriptor(&own.user,&own.logon)).unwrap();
        drop(open_client(&name).unwrap());   // came and went before the agent accepted it
        // Nobody else is there yet: the wait ends empty-handed, but the instance is free again.
        assert_eq!(wait_for_client(&server,Instant::now()+Duration::from_millis(100)).unwrap_err(),NOT_CONNECTED);
        // 0.14.12: ERROR_PIPE_BUSY here, for every client, until the agent's wait ran out.
        let client=open_client(&name).expect("the next client reaches the agent");
        wait_for_client(&server,Instant::now()+Duration::from_secs(2)).unwrap();
        drop(client);
    }

    #[test]
    fn a_long_reply_waiting_whole_is_read_in_one_poll() {
        let (mut server,mut client)=connected_pair("Long");
        // Within the pipe's 64 KB: all of it waits. Read 8 KB per poll, it took eight naps.
        write_frame(&mut client,&json!({"notes":"字".repeat(18_000)})).unwrap();
        let mut line=Vec::new();
        let message=try_read_frame(&mut server,&mut line).unwrap().expect("one poll, the whole frame");
        assert_eq!(message["notes"].as_str().unwrap().chars().count(),18_000);
        assert!(line.is_empty()&&try_read_frame(&mut server,&mut line).unwrap().is_none());
    }

    #[test]
    fn real_pipe_refuses_an_overlong_received_frame() {
        let (mut server,client)=connected_pair("Frame");
        let read=std::thread::spawn(move||read_frame(&mut server,Duration::from_secs(5)));
        let mut bytes=vec![b'x';MAX_LINE+2];bytes[MAX_LINE+1]=b'\n';
        let _=transfer(&client,&mut bytes,true,Duration::from_secs(5));
        assert!(read.join().unwrap().unwrap_err().contains("1 MB"));
    }

    #[test]
    fn a_client_that_comes_between_two_waits_is_still_accepted() {
        let own=own_identity().unwrap();
        let name=format!(r"\\.\pipe\DotVoice.Agent.Test.Between.{}",std::process::id());
        let server=create(&name,&descriptor(&own.user,&own.logon)).unwrap();
        let started=Instant::now();
        assert_eq!(wait_for_client(&server,started+Duration::from_millis(80)).unwrap_err(),NOT_CONNECTED);
        assert!(started.elapsed()>=Duration::from_millis(75)&&started.elapsed()<Duration::from_secs(2),"{:?}",started.elapsed());
        // The agent looks whether the interface still runs here (await_interface), then waits again.
        let mut client=open_client(&name).unwrap();
        wait_for_client(&server,Instant::now()+Duration::from_secs(2)).unwrap();
        write_frame(&mut client,&json!({"n":1})).unwrap();
        let mut server=server;
        assert_eq!(read_frame(&mut server,Duration::from_secs(2)).unwrap()["n"],1);
        // One that comes while the agent sleeps in the wait is taken at once.
        drop((server,client));
        let server=create(&name,&descriptor(&own.user,&own.logon)).unwrap();
        let accept=std::thread::spawn(move||{wait_for_client(&server,Instant::now()+Duration::from_secs(10)).unwrap();(server,Instant::now())});
        std::thread::sleep(Duration::from_millis(150));
        let came=Instant::now();
        let client=open_client(&name).unwrap();
        let (_server,taken)=accept.join().unwrap();
        assert!(taken.saturating_duration_since(came)<Duration::from_secs(1),"{:?}",taken-came);
        drop(client);
    }

    #[test]
    fn a_waiting_reader_wakes_at_once_and_holds_up_no_write() {
        let (server,mut client)=connected_pair("Wait");
        let mut reader=server.try_clone().unwrap();let mut server=server;
        let (send,recv)=std::sync::mpsc::channel();
        let read=std::thread::spawn(move||{
            let mut line=Vec::new();
            loop {
                match next_frame(&mut reader,&mut line,Duration::from_secs(20)) {
                    Ok(Some(message))=>send.send((message,Instant::now())).unwrap(),
                    Ok(None)=>panic!("twenty seconds without a frame"),
                    Err(_)=>return Instant::now(),
                }
            }
        });
        let mut worst=Duration::ZERO;
        for n in 0..40u64 {
            std::thread::sleep(Duration::from_millis(5));   // the reader sleeps in its read
            // On a synchronous handle this write would wait for that read: for ever.
            let started=Instant::now();
            write_frame(&mut server,&json!({"event":"level","data":n})).unwrap();
            assert_eq!(read_frame(&mut client,Duration::from_secs(2)).unwrap()["data"],n);
            assert!(started.elapsed()<Duration::from_secs(1),"{:?}",started.elapsed());
            let sent=Instant::now();
            write_frame(&mut client,&json!({"id":n})).unwrap();
            let (message,taken)=recv.recv_timeout(Duration::from_secs(2)).unwrap();
            assert_eq!(message["id"],n);
            worst=worst.max(taken.saturating_duration_since(sent));
        }
        assert!(worst<Duration::from_millis(500),"{worst:?}");
        let closed=Instant::now();
        drop(client);
        assert!(read.join().unwrap().saturating_duration_since(closed)<Duration::from_secs(2),"a closed end ends the wait");
    }

    #[test]
    fn a_wait_given_up_never_loses_what_came_in_that_moment() {
        // Every wait is given up after a millisecond or so while frames keep coming: the byte a
        // cancelled read had already taken must count, or the frame it belongs to is broken.
        let (mut server,mut client)=connected_pair("Race");
        const FRAMES:u64=1500;
        let write=std::thread::spawn(move||{
            for n in 0..FRAMES {
                write_frame(&mut client,&json!({"id":n,"text":"字".repeat((n%7) as usize)})).unwrap();
                if n%3==0 {std::thread::sleep(Duration::from_micros(300+(n%11)*170));}
            }
            client
        });
        let (mut line,mut quiet,mut next)=(Vec::new(),0u32,0u64);
        let until=Instant::now()+Duration::from_secs(30);
        while next<FRAMES {
            assert!(Instant::now()<until,"frame {next} never came");
            match next_frame(&mut server,&mut line,Duration::from_millis(next%2)).unwrap() {
                Some(message)=>{
                    assert_eq!(message["id"],next);
                    assert_eq!(message["text"].as_str().unwrap().chars().count() as u64,next%7);
                    next+=1;
                }
                None=>quiet+=1,
            }
        }
        assert!(quiet>0,"some waits were given up");
        assert!(line.is_empty());
        drop(write.join().unwrap());
    }
}
