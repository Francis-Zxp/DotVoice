//! Headless administrator task. No Tauri context, window, tray, or user-controlled executable.

use crate::agent_pipe::{self, Handle, MAX_LINE, PROTOCOL};
use serde_json::{json, Value};
use std::ffi::c_void;
use std::fs::{File, OpenOptions};
use std::io::{BufRead, BufReader, Read, Write};
use std::os::windows::io::{AsRawHandle, FromRawHandle};
use std::path::Path;
use std::ptr::{null, null_mut};
use std::sync::{atomic::{AtomicBool, Ordering}, mpsc::{self, RecvTimeoutError}, Arc};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use windows_sys::Win32::Foundation::*;
use windows_sys::Win32::Security::SECURITY_ATTRIBUTES;
use windows_sys::Win32::System::JobObjects::*;
use windows_sys::Win32::System::Pipes::{CreatePipe, SetNamedPipeHandleState, PIPE_NOWAIT};
use windows_sys::Win32::System::SystemInformation::GetLocalTime;
use windows_sys::Win32::System::Threading::*;

const QUEUE_LIMIT: usize = 64;
const EXIT_WAIT: Duration = Duration::from_secs(45);
/// At logon, for Explorer's desktop (seconds on an idle PC; a slow disk or a busy logon takes longer).
const DESKTOP_WAIT: Duration = Duration::from_secs(180);
const LOG_LIMIT: u64 = 1 << 20;
/// The longest the relay sleeps with nobody speaking: only a look at whether both sides still live,
/// which a closed pipe tells it at once anyway.
const LOOK: Duration = Duration::from_secs(10);
const VERSION: &str = env!("CARGO_PKG_VERSION");
const METHODS: &[&str] = &[
    "snapshot", "action", "clear_result", "mark", "set_mode", "toggle_mode", "note_record", "notes",
    "update_note", "delete_note", "restore_note", "set_note_tags", "set_tool", "preview_tool",
    "dismiss_reminder", "check_updates", "dismiss_update", "select_device", "tidepool_action",
    "prefs_set", "bindings", "binding_learn", "binding_cancel", "binding_skip", "binding_set",
    "binding_reset", "probe", "sound_preview", "set_visible", "hotkey", "copy_text", "rename_instance",
    "secret_set", "secret_delete", "secret_status", "engine_test", "hotkey_detect", "openless_status",
    "wizard_test", "mic_meter",
];

#[derive(Debug, PartialEq)]
enum Request { Business, Shutdown, Maintenance(String) }

fn validate_request(message: &Value) -> Result<Request, String> {
    let object = message.as_object().ok_or("管理员核心只接受对象请求")?;
    if object.keys().any(|key| !matches!(key.as_str(), "id" | "method" | "params")) { return Err("管理员请求包含未知字段".into()); }
    if !message["params"].is_object() { return Err("管理员核心只接受对象参数".into()); }
    if !message["id"].is_null() && message["id"].as_u64().is_none() { return Err("管理员请求 ID 无效".into()); }
    let method = message["method"].as_str().ok_or("管理员请求缺少方法")?;
    match method {
        "shutdown" => Ok(Request::Shutdown),
        "elevation_maintenance" => {
            if message["params"]["enabled"] != true { return Err("管理员维护需要先停止核心".into()); }
            let token = message["params"]["token"].as_str().filter(|token| !token.is_empty() && token.len() <= 128).ok_or("管理员维护标识无效")?;
            Ok(Request::Maintenance(token.to_string()))
        }
        method if METHODS.contains(&method) => Ok(Request::Business),
        _ => Err("管理员代理不支持此方法".into()),
    }
}

/// A failed or denied mutex query never means that it is safe to create another core.
pub fn core_available() -> Result<(), String> {
    unsafe {
        let mutex = OpenMutexW(PROCESS_SYNCHRONIZE, 0, agent_pipe::wide(r"Local\DotVoice-core").as_ptr());
        if !mutex.is_null() { CloseHandle(mutex); return Err("另一个点声核心正在运行".into()); }
        let error = GetLastError();
        if error == ERROR_FILE_NOT_FOUND { Ok(()) } else { Err(format!("无法确认点声核心已退出（Windows 错误 {error}）")) }
    }
}

fn quote(text: &str) -> String {
    let mut result = String::from("\"");
    let mut slashes = 0;
    for ch in text.chars() {
        if ch == '\\' { slashes += 1; continue; }
        if ch == '"' { result.extend(std::iter::repeat('\\').take(slashes * 2 + 1)); }
        else { result.extend(std::iter::repeat('\\').take(slashes)); }
        result.push(ch); slashes = 0;
    }
    result.extend(std::iter::repeat('\\').take(slashes * 2));
    result.push('"'); result
}

fn keep_env(name: &str) -> bool {
    matches!(name.to_ascii_uppercase().as_str(), "APPDATA" | "LOCALAPPDATA" | "USERPROFILE" | "HOMEDRIVE" | "HOMEPATH" | "USERNAME" | "USERDOMAIN" | "USERDOMAIN_ROAMINGPROFILE" | "COMPUTERNAME" | "NUMBER_OF_PROCESSORS" | "PROCESSOR_ARCHITECTURE" | "PROCESSOR_IDENTIFIER" | "PROCESSOR_LEVEL" | "PROCESSOR_REVISION")
}

fn core_environment(temp: &Path, system: &Path, windows: &Path, values: impl IntoIterator<Item=(std::ffi::OsString,std::ffi::OsString)>) -> Vec<u16> {
    let mut values: Vec<(String,String)> = values.into_iter().filter_map(|(name,value)| {
        let name=name.into_string().ok()?;
        keep_env(&name).then(|| (name,value.to_string_lossy().into_owned()))
    }).collect();
    values.extend([
        ("SystemRoot".into(),windows.to_string_lossy().into_owned()),
        ("WINDIR".into(),windows.to_string_lossy().into_owned()),
        ("PATH".into(),format!("{};{}",system.display(),windows.display())),
        ("TEMP".into(),temp.to_string_lossy().into_owned()),
        ("TMP".into(),temp.to_string_lossy().into_owned()),
        ("PYTHONIOENCODING".into(),"utf-8".into()),
        ("PYTHONUNBUFFERED".into(),"1".into()),
    ]);
    values.sort_by_key(|(name,_)|name.to_ascii_uppercase());
    let mut block=Vec::new();
    for (name,value) in values { block.extend(format!("{name}={value}").encode_utf16()); block.push(0); }
    block.push(0); block
}

struct Core { process: Handle, job: Handle, stdin: File, stdout: Option<File>, pid: u32 }
impl Core {
    fn start(root: &Path, temp: &Path, copy: &Value) -> Result<Self,String> {
        core_available()?;
        let exe=root.join("core").join("dotvoice-core.exe");
        let data=crate::protected::user_data().ok_or("找不到点声用户目录")?;
        let command=[quote(&exe.to_string_lossy()),"--data".into(),quote(&data.to_string_lossy()),"--administrator-copy-status".into(),quote(&copy.to_string())].join(" ");
        let mut command=agent_pipe::wide(&command);
        let system=crate::elevation::windows_folder(true);
        let windows=crate::elevation::windows_folder(false);
        let environment=core_environment(temp,&system,&windows,std::env::vars_os());
        let log=open_log(temp,"agent-core.log","agent-core.prev.log").map_err(|e|e.to_string())?;
        unsafe {
            let job=Handle(CreateJobObjectW(null(),null()));
            if job.0.is_null() { return Err("无法创建管理员核心作业".into()); }
            let mut limit:JOBOBJECT_EXTENDED_LIMIT_INFORMATION=std::mem::zeroed();
            limit.BasicLimitInformation.LimitFlags=JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            if SetInformationJobObject(job.0,JobObjectExtendedLimitInformation,(&limit as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),std::mem::size_of_val(&limit) as u32)==0 {
                return Err("无法保护管理员核心的生命周期".into());
            }
            let inherit=SECURITY_ATTRIBUTES {nLength:std::mem::size_of::<SECURITY_ATTRIBUTES>() as u32,lpSecurityDescriptor:null_mut(),bInheritHandle:1};
            let (mut child_in,mut parent_in,mut parent_out,mut child_out)=(null_mut(),null_mut(),null_mut(),null_mut());
            if CreatePipe(&mut child_in,&mut parent_in,&inherit,0)==0 { return Err("无法创建管理员核心输入管道".into()); }
            let child_in=Handle(child_in); let parent_in=Handle(parent_in);
            // Anonymous pipes are NPFS pipes too. Fail closed if Windows cannot put the
            // administrator's write end in nonblocking mode before any child is created.
            if SetNamedPipeHandleState(parent_in.0,&PIPE_NOWAIT,null(),null())==0 {return Err("无法限制管理员核心输入等待时间".into());}
            if CreatePipe(&mut parent_out,&mut child_out,&inherit,0)==0 { return Err("无法创建管理员核心输出管道".into()); }
            let parent_out=Handle(parent_out); let child_out=Handle(child_out);
            if SetHandleInformation(parent_in.0,HANDLE_FLAG_INHERIT,0)==0 || SetHandleInformation(parent_out.0,HANDLE_FLAG_INHERIT,0)==0
                || SetHandleInformation(log.as_raw_handle(),HANDLE_FLAG_INHERIT,HANDLE_FLAG_INHERIT)==0 { return Err("无法限制管理员核心句柄".into()); }
            let mut startup:STARTUPINFOW=std::mem::zeroed();
            startup.cb=std::mem::size_of::<STARTUPINFOW>() as u32; startup.dwFlags=STARTF_USESTDHANDLES;
            startup.hStdInput=child_in.0;startup.hStdOutput=child_out.0;startup.hStdError=log.as_raw_handle();
            let mut process:PROCESS_INFORMATION=std::mem::zeroed();
            let launched=CreateProcessW(agent_pipe::wide(&exe.to_string_lossy()).as_ptr(),command.as_mut_ptr(),null(),null(),1,
                CREATE_NO_WINDOW|CREATE_SUSPENDED|CREATE_UNICODE_ENVIRONMENT,environment.as_ptr().cast::<c_void>(),agent_pipe::wide(&root.join("core").to_string_lossy()).as_ptr(),&startup,&mut process);
            SetHandleInformation(log.as_raw_handle(),HANDLE_FLAG_INHERIT,0);
            if launched==0 { return Err(format!("无法启动管理员核心（Windows 错误 {}）",GetLastError())); }
            let process_handle=Handle(process.hProcess);let thread=Handle(process.hThread);
            if AssignProcessToJobObject(job.0,process_handle.0)==0 || ResumeThread(thread.0)==u32::MAX {
                TerminateProcess(process_handle.0,1);WaitForSingleObject(process_handle.0,5000);
                return Err("无法将管理员核心放入受保护作业，核心未运行".into());
            }
            let stdin=File::from_raw_handle(parent_in.0);std::mem::forget(parent_in);
            let stdout=File::from_raw_handle(parent_out.0);std::mem::forget(parent_out);
            Ok(Self {process:process_handle,job,stdin,stdout:Some(stdout),pid:process.dwProcessId})
        }
    }
    fn exited(&self)->bool { unsafe {WaitForSingleObject(self.process.0,0)==WAIT_OBJECT_0} }
    fn stop(&mut self)->Result<(),String> {
        if self.exited() {return Ok(());}
        // The core's shutdown finally block cancels recording and releases input/devices.
        let _=agent_pipe::write_frame_with_timeout(&mut self.stdin,&json!({"id":null,"method":"shutdown","params":{}}),Duration::from_secs(1));
        if unsafe {WaitForSingleObject(self.process.0,EXIT_WAIT.as_millis() as u32)}==WAIT_OBJECT_0 {return Ok(());}
        unsafe {TerminateJobObject(self.job.0,1);}
        if unsafe {WaitForSingleObject(self.process.0,5000)}!=WAIT_OBJECT_0 { return Err("管理员核心未确认退出".into()); }
        // Do not claim that forced termination ran input/device cleanup.
        Err("管理员核心未能及时清理，已结束管理员核心".into())
    }
}
impl Drop for Core { fn drop(&mut self) { let _=self.stop(); } }

fn millis()->u64 { SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis().min(u64::MAX as u128) as u64 }
/// An append-only log in the protected Temp, kept small: past 1 MB it starts over and the part
/// before stays under `previous`.
fn open_log(temp:&Path,name:&str,previous:&str)->std::io::Result<File> {
    let path=temp.join(name);
    if std::fs::metadata(&path).is_ok_and(|meta|meta.len()>LOG_LIMIT) { let _=std::fs::rename(&path,temp.join(previous)); }
    OpenOptions::new().create(true).append(true).open(&path)
}

/// One line in Temp\agent.log. The logon task has no window, and its exit code 1 says nothing:
/// seven failed logons in a row (2026-11-25 to 11-30) left no trace of why. Only ever in the
/// protected copy, whose Temp no ordinary program can redirect.
pub fn log(text:&str) {
    let Some(temp)=crate::protected::root().map(|root|root.join("Temp")) else {return};
    if crate::protected::assert_no_reparse(&temp.join("agent.log"),true).is_err() {return;}
    let now=unsafe {let mut now=std::mem::zeroed();GetLocalTime(&mut now);now};
    if let Ok(mut file)=open_log(&temp,"agent.log","agent.prev.log") {
        let _=writeln!(file,"{}",log_line(&now,std::process::id(),text));
    }
}

fn log_line(at:&SYSTEMTIME,pid:u32,text:&str)->String {
    let text=text.replace(['\r','\n']," ");
    format!("{:04}-{:02}-{:02} {:02}:{:02}:{:02}.{:03} [{pid}] {} {text}",at.wYear,at.wMonth,at.wDay,at.wHour,at.wMinute,at.wSecond,at.wMilliseconds,VERSION)
}

fn receipt(temp:&Path,phase:&str,pid:Option<u32>,token:Option<&str>)->Result<(),String> {
    let path=temp.join("session-state.json");
    crate::protected::assert_no_reparse(&path,true)?;
    let value=json!({"agent_protocol":PROTOCOL,"phase":phase,"maintenance":token.is_some(),"pid":std::process::id(),"core_pid":pid,"core_stopped":pid.is_none(),"maintenance_token":token,"started":millis()});
    let pending=temp.join("agent-session.tmp");crate::protected::assert_no_reparse(&pending,true)?;
    std::fs::write(&pending,value.to_string()).map_err(|e|e.to_string())?;
    std::fs::rename(&pending,&path).map_err(|e|e.to_string())
}

/// What the relay waits for, in the order it happens: one queue it sleeps on. Up to 0.14.13 it looked
/// at both sides every 8-20 ms, some sixty times a second all day.
enum Turn { Core(Value), CoreClosed, Ui(Result<Value,String>) }
type Relay=(mpsc::SyncSender<Turn>,mpsc::Receiver<Turn>,Arc<AtomicBool>);

/// The core's stdout, line by line, into a bounded queue. A full queue waits: the core then
/// waits on its own stdout. A burst of events while recording is no reason to stop it.
fn relay(core:&mut Core)->Relay {
    let (send,recv)=mpsc::sync_channel(QUEUE_LIMIT);
    let failed=Arc::new(AtomicBool::new(false));let failure=Arc::clone(&failed);
    let stdout=core.stdout.take().expect("a started core has its stdout");
    let turns=send.clone();
    std::thread::spawn(move||{
        let mut reader=BufReader::new(stdout);
        loop {
            let mut line=Vec::new();
            match (&mut reader).take((MAX_LINE+2) as u64).read_until(b'\n',&mut line) {
                Ok(0)=>break,
                Ok(_)=>{
                    if line.last()!=Some(&b'\n') || line.len()>MAX_LINE+1 {failure.store(true,Ordering::SeqCst);break;}
                    let Ok(message)=serde_json::from_slice::<Value>(&line) else {continue};
                    if turns.send(Turn::Core(message)).is_err() {return;}
                }
                Err(_)=>{failure.store(true,Ordering::SeqCst);break;}
            }
        }
        let _=turns.send(Turn::CoreClosed);
    });
    (send,recv,failed)
}

/// The interface's requests into the same queue, until its pipe closes. Reading holds up no write:
/// the pipe is asynchronous (agent_pipe).
fn listen(server:&File,turns:mpsc::SyncSender<Turn>)->Result<(),String> {
    let mut reader=server.try_clone().map_err(|error|error.to_string())?;
    std::thread::Builder::new().name("interface-requests".into()).spawn(move||{
        let mut line=Vec::new();
        loop {
            let turn=match agent_pipe::next_frame(&mut reader,&mut line,Duration::from_secs(30)) {
                Ok(None)=>continue,
                Ok(Some(request))=>Turn::Ui(Ok(request)),
                Err(error)=>{let _=turns.send(Turn::Ui(Err(error)));return;}
            };
            if turns.send(turn).is_err() {return;}
        }
    }).map(|_|()).map_err(|error|error.to_string())
}

/// Relays both ways until the interface asks for the end (shutdown, maintenance: Ok with that
/// request's id, `token` with the maintenance one), or until either side has gone.
fn converse(server:&mut File,core_stdin:&mut File,turns:&mpsc::Receiver<Turn>,failed:&AtomicBool,
    core_exited:impl Fn()->bool,peer_exited:impl Fn()->bool,token:&mut Option<String>)->Result<Value,String> {
    let mut in_flight=0usize;
    loop {
        if peer_exited() {return Err("普通权限界面已退出".into());}
        let turn=match turns.recv_timeout(LOOK) {
            Ok(turn)=>turn,
            Err(RecvTimeoutError::Timeout) if !core_exited()=>continue,
            Err(_)=>Turn::CoreClosed,
        };
        if failed.load(Ordering::SeqCst) {return Err("管理员核心输出超限，已停止管理员核心".into());}
        let request=match turn {
            Turn::Core(message)=>{
                if message.get("id").is_some() {in_flight=in_flight.saturating_sub(1);}
                agent_pipe::write_frame(server,&message)?;
                continue;
            }
            Turn::CoreClosed=>{
                let _=agent_pipe::write_frame(server,&json!({"event":"core_exit","data":{"restarting":false,"message":"管理员核心已退出，请重试连接"}}));
                return Err("管理员核心已退出".into());
            }
            Turn::Ui(request)=>request?,
        };
        match validate_request(&request) {
            Ok(Request::Business)=>{
                if in_flight>=QUEUE_LIMIT {
                    agent_pipe::write_frame(server,&json!({"id":request["id"],"error":"管理员核心正忙，请稍后再试"}))?;
                    continue;
                }
                agent_pipe::write_frame(core_stdin,&request)?;
                in_flight+=1;
            }
            Ok(control)=>{
                if let Request::Maintenance(lease)=control {*token=Some(lease);}
                return Ok(request["id"].clone());
            }
            Err(error)=>agent_pipe::write_frame(server,&json!({"id":request["id"],"error":error}))?,
        }
    }
}

/// Stop the core while its output is still read: nobody reading its stdout, a blocked write
/// could keep it from its shutdown deadline.
fn shut(mut core:Core,recv:mpsc::Receiver<Turn>)->Result<(),String> {
    std::thread::spawn(move||while recv.recv().is_ok() {});
    core.stop()
}

/// Wait for the interface to connect. One that ends before that (WebView2 refused at a busy logon) is
/// opened once more; an exit code of 0 is a DotVoice already open taking over, which then connects.
fn await_interface<T>(
    limit:Duration,
    mut accept:impl FnMut()->Result<T,String>,
    mut ended:impl FnMut()->Option<u32>,
    mut reopen:impl FnMut()->Result<(),String>,
)->Result<T,String> {
    let until=std::time::Instant::now()+limit;
    let mut again=true;
    loop {
        match accept() {
            Err(error) if error==agent_pipe::NOT_CONNECTED && std::time::Instant::now()<until=>{}
            outcome=>return outcome,
        }
        let Some(code)=ended().filter(|code|*code!=0) else {continue};
        log(&format!("the interface ended (code 0x{code:x}) before it connected{}",if again {"; opened once more"} else {""}));
        if !again {return Err(format!("普通权限界面启动后立即退出（代码 0x{code:x}）"));}
        again=false;
        reopen()?;
    }
}

/// The whole task, its beginning and its end in the log.
pub fn run()->Result<(),String> {
    log("started");
    let outcome=serve();
    log(&match &outcome {Ok(())=>"ended".to_string(),Err(error)=>format!("ended: {error}")});
    outcome
}

fn serve()->Result<(),String> {
    let own=agent_pipe::own_identity()?;
    if !own.elevated || own.integrity<0x3000 || own.session==0 {return Err("管理员代理需要当前桌面会话的管理员令牌".into());}
    let exe=std::env::current_exe().map_err(|e|e.to_string())?;
    let copy=crate::protected::verify_agent_start(&exe,&own.user)?;
    let root=exe.parent().ok_or("管理员副本路径无效")?;
    let temp=root.join("Temp");crate::protected::assert_no_reparse(&temp,false)?;
    let mut server=agent_pipe::Server::create(own)?;
    receipt(&temp,"waiting",None,None)?;
    let source=crate::protected::source_root().ok_or("找不到普通安装目录")?.join("DotVoice.exe");
    let args=["--attach","--hidden","--no-elevate"].map(str::to_string);
    let open=|limit|crate::elevation::open_interface(&source,&args,limit)
        .map_err(|error|format!("无法以普通权限打开点声界面，未启动管理员核心：{error}"));
    let (interface,waited)=open(DESKTOP_WAIT)?;
    let interface=std::cell::RefCell::new(interface);
    log(&if waited.is_zero() {"interface opened".to_string()} else {format!("interface opened; the desktop came up {:.1} s after this start",waited.as_secs_f32())});
    // The core starts while the interface loads (about three seconds each, side by side). The
    // core mutex keeps it the only one - a local core still running means it waits for the hello
    // below - and its first words (the ready snapshot) wait in the queue for the interface.
    let mut early=Core::start(root,&temp,&copy).ok().map(|mut core| { let stream=relay(&mut core); (core,stream) });
    let greeting=(|| {
        let peer=await_interface(Duration::from_secs(90),||server.accept(Duration::from_secs(2)),
            ||interface.borrow().exit_code(),
            ||{let (next,_)=open(Duration::from_secs(10))?;interface.replace(next);Ok(())})?;
        let hello=agent_pipe::read_frame(&mut server.file,Duration::from_secs(15))?;
        Ok::<_,String>((peer,hello))
    })();
    let (peer,hello)=match greeting {
        Ok(greeting)=>greeting,
        Err(error)=>{ if let Some((core,(_,recv,_)))=early.take() {let _=shut(core,recv);} return Err(error); }
    };
    if hello["agent"]=="stop" {
        if hello["app_version"]!=VERSION || hello["agent_protocol"].as_u64()!=Some(PROTOCOL) {return Err(agent_pipe::VERSION_MISMATCH.into());}
        let token=hello["token"].as_str().filter(|t|!t.is_empty()&&t.len()<=128).ok_or("管理员维护标识无效")?;
        if let Some((core,(_,recv,_)))=early.take() {shut(core,recv)?;}
        receipt(&temp,"stopped",None,Some(token))?;
        return agent_pipe::write_frame(&mut server.file,&json!({"agent":"stopped","core_exited":true,"agent_exiting":true}));
    }
    if let Err(error)=agent_pipe::validate_hello(&hello,VERSION,true) {
        if let Some((core,(_,recv,_)))=early.take() {let _=shut(core,recv);}
        let _=agent_pipe::write_frame(&mut server.file,&json!({"agent":"hello","app_version":VERSION,"agent_protocol":PROTOCOL,"core_pid":null,"error":error}));
        return Err(error);
    }
    let (mut core,(turns,recv,failed))=match early.take() {
        Some(started)=>started,
        None=>{ let mut core=Core::start(root,&temp,&copy)?; let stream=relay(&mut core); (core,stream) }
    };
    receipt(&temp,"running",Some(core.pid),None)?;
    log("interface connected, core running");
    agent_pipe::write_frame(&mut server.file,&json!({"agent":"hello","app_version":VERSION,"agent_protocol":PROTOCOL,"core_pid":core.pid}))?;
    let mut token=None;
    let process=core.process.0;
    let outcome=listen(&server.file,turns).and_then(|()|converse(&mut server.file,&mut core.stdin,&recv,&failed,
        ||unsafe {WaitForSingleObject(process,0)==WAIT_OBJECT_0},||peer.exited(),&mut token));
    // Keep reading the core while it shuts down: with nobody reading its stdout it could
    // block on a write and miss the shutdown deadline.
    std::thread::spawn(move||while recv.recv().is_ok() {});
    let stopped=core.stop();
    if stopped.is_ok() {receipt(&temp,"stopped",None,token.as_deref())?;}
    match outcome {
        Ok(id)=>{
            let reply=match &stopped {
                Ok(())=>json!({"id":id,"result":{"core_exited":true,"agent_exiting":true,"maintenance":token.is_some()}}),
                Err(error)=>json!({"id":id,"error":error}),
            };
            let _=agent_pipe::write_frame(&mut server.file,&reply);
            stopped
        }
        Err(error)=>stopped.and(Err(error)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::windows::{io::IntoRawHandle,process::CommandExt};
    use std::process::{Command,Stdio};

    #[test]
    fn the_agents_log_lines_carry_their_time_process_and_version_on_one_line() {
        let at=SYSTEMTIME {wYear:2026,wMonth:11,wDayOfWeek:1,wDay:30,wHour:20,wMinute:11,wSecond:34,wMilliseconds:82};
        assert_eq!(log_line(&at,12424,"ended: 没有桌面\r\n再试"),format!("2026-11-30 20:11:34.082 [12424] {VERSION} ended: 没有桌面  再试"));
    }

    #[test]
    fn a_log_past_its_limit_starts_over_and_keeps_the_part_before() {
        let folder=std::env::temp_dir().join(format!("dotvoice-agent-log-{}",std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        writeln!(open_log(&folder,"agent.log","agent.prev.log").unwrap(),"first").unwrap();
        writeln!(open_log(&folder,"agent.log","agent.prev.log").unwrap(),"second").unwrap();
        assert_eq!(std::fs::read_to_string(folder.join("agent.log")).unwrap(),"first\nsecond\n");
        std::fs::write(folder.join("agent.log"),vec![b'x';LOG_LIMIT as usize+1]).unwrap();
        writeln!(open_log(&folder,"agent.log","agent.prev.log").unwrap(),"third").unwrap();
        assert_eq!(std::fs::read_to_string(folder.join("agent.log")).unwrap(),"third\n");
        assert_eq!(std::fs::metadata(folder.join("agent.prev.log")).unwrap().len(),LOG_LIMIT+1);
        std::fs::remove_dir_all(&folder).unwrap();
    }

    #[test]
    fn an_interface_that_ends_at_once_is_opened_once_more() {
        let not_yet=||Err::<u8,_>(agent_pipe::NOT_CONNECTED.to_string());
        let long=Duration::from_secs(30);
        // (accept turns until it connects, exit codes seen, opened again, outcome)
        let run=|connect_at:usize,codes:&[Option<u32>]| {
            let (mut turn,mut look,mut opened)=(0usize,0usize,0usize);
            let outcome=await_interface(long,||{turn+=1;if turn>connect_at {Ok(7u8)} else {not_yet()}},
                ||{look+=1;codes.get(look-1).copied().flatten()},||{opened+=1;Ok(())});
            (outcome,opened)
        };
        assert_eq!(run(2,&[None,None]),(Ok(7),0),"still loading: only waited for");
        assert_eq!(run(2,&[Some(5),None]),(Ok(7),1),"ended with an error: a second one");
        assert_eq!(run(2,&[Some(0),Some(0)]),(Ok(7),0),"a DotVoice already open took over, and connects");
        let (outcome,opened)=run(9,&[Some(5),None,Some(5)]);
        assert_eq!(opened,1);
        assert!(outcome.unwrap_err().contains("0x5"),"the log says how it ended");
        assert_eq!(await_interface(Duration::ZERO,not_yet,||None,||Ok(())),Err(agent_pipe::NOT_CONNECTED.to_string()));
        assert_eq!(await_interface(long,||Err::<u8,_>("管道拒绝".into()),||None,||Ok(())),Err("管道拒绝".to_string()),"any other answer is the answer");
    }

    fn disposable_stdio_core()->(Core,Handle,File) {
        struct Starting(Option<std::process::Child>);
        impl Drop for Starting {
            fn drop(&mut self) {
                if let Some(child)=self.0.as_mut() {let _=child.kill();let _=child.wait();}
            }
        }
        let python=Path::new(env!("CARGO_MANIFEST_DIR")).join("../..").join(".venv/Scripts/python.exe");
        let script="import json,sys,time\nrequest=json.loads(sys.stdin.buffer.readline())\nassert request=={'id':None,'method':'shutdown','params':{}},request\nprint('{\"shutdown_received\":true,\"cleanup_complete\":true}',flush=True)\ntime.sleep(.15)\n";
        let mut starting=Starting(Some(Command::new(python).args(["-I","-u","-c",script])
            .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null())
            .creation_flags(CREATE_NO_WINDOW).spawn().unwrap()));
        let child=starting.0.as_mut().unwrap();
        unsafe {
            let process=Handle(OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION|PROCESS_SYNCHRONIZE|PROCESS_TERMINATE|PROCESS_SET_QUOTA,0,child.id()));
            assert!(!process.0.is_null(),"{}",std::io::Error::last_os_error());
            let witness=Handle(OpenProcess(PROCESS_SYNCHRONIZE|PROCESS_QUERY_LIMITED_INFORMATION,0,child.id()));
            assert!(!witness.0.is_null(),"{}",std::io::Error::last_os_error());
            let job=Handle(CreateJobObjectW(null(),null()));
            assert!(!job.0.is_null(),"{}",std::io::Error::last_os_error());
            let mut limit:JOBOBJECT_EXTENDED_LIMIT_INFORMATION=std::mem::zeroed();
            limit.BasicLimitInformation.LimitFlags=JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            assert_ne!(SetInformationJobObject(job.0,JobObjectExtendedLimitInformation,
                (&limit as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),std::mem::size_of_val(&limit) as u32),0);
            assert_ne!(AssignProcessToJobObject(job.0,process.0),0,"{}",std::io::Error::last_os_error());
            let stdin=File::from_raw_handle(child.stdin.take().unwrap().into_raw_handle());
            assert_ne!(SetNamedPipeHandleState(stdin.as_raw_handle(),&PIPE_NOWAIT,null(),null()),0);
            let stdout=File::from_raw_handle(child.stdout.take().unwrap().into_raw_handle());
            let output=stdout.try_clone().unwrap();
            let core=Core {process,job,stdin,stdout:Some(stdout),pid:child.id()};
            // Core now owns the process through its exclusive Job. The temporary Child
            // only closes its duplicate handle; the guard remains for setup failures.
            drop(starting.0.take());
            (core,witness,output)
        }
    }

    fn assert_orderly_fixture_exit(witness:&Handle,mut output:File) {
        assert_eq!(unsafe {WaitForSingleObject(witness.0,0)},WAIT_OBJECT_0,"agent cleanup must wait for the actual process exit");
        let mut code=0;
        assert_ne!(unsafe {GetExitCodeProcess(witness.0,&mut code)},0);
        assert_eq!(code,0,"the fixture must exit itself after processing shutdown");
        let mut result=String::new();output.read_to_string(&mut result).unwrap();
        assert_eq!(serde_json::from_str::<Value>(result.trim()).unwrap(),json!({"shutdown_received":true,"cleanup_complete":true}));
    }

    #[test]
    fn core_stop_waits_for_real_orderly_shutdown_before_acknowledging_exit() {
        let (mut core,witness,output)=disposable_stdio_core();
        assert!(!core.exited());
        let started=std::time::Instant::now();
        core.stop().unwrap();
        assert!(started.elapsed()>=Duration::from_millis(100),"stop must wait past the shutdown message until cleanup finishes");
        assert_orderly_fixture_exit(&witness,output);
        core.stop().unwrap();
    }

    #[test]
    fn dropping_the_agent_core_on_disconnect_releases_the_real_child_orderly() {
        let (core,witness,output)=disposable_stdio_core();
        assert!(!core.exited());
        drop(core);
        assert_orderly_fixture_exit(&witness,output);
    }

    #[test]
    fn business_whitelist_matches_core_and_excludes_ui_and_control_methods() {
        let source=include_str!("../../../bridge/core.py");
        let source=source.split("    def methods(self):").nth(1).unwrap();
        let mut actual=Vec::new();
        for segment in source.split('\'').skip(1).step_by(2) {
            if segment.chars().all(|c|c.is_ascii_lowercase()||c=='_') {actual.push(segment);}
        }
        actual.retain(|m|!["open_url","open_diagnostics","log_ui_error"].contains(m));actual.sort();
        let mut allowed=METHODS.to_vec();allowed.sort();assert_eq!(allowed,actual);
        for method in ["open_url","open_diagnostics","log_ui_error","unknown"] {assert!(validate_request(&json!({"id":1,"method":method,"params":{}})).is_err());}
        assert_eq!(validate_request(&json!({"id":1,"method":"snapshot","params":{}})),Ok(Request::Business));
        for params in [Value::Null,json!([]),json!(1)] {assert!(validate_request(&json!({"id":1,"method":"snapshot","params":params})).is_err());}
        assert_eq!(validate_request(&json!({"id":1,"method":"shutdown","params":{}})),Ok(Request::Shutdown));
        assert_eq!(validate_request(&json!({"id":1,"method":"elevation_maintenance","params":{"enabled":true,"token":"test"}})),Ok(Request::Maintenance("test".into())));
    }
    #[test]
    fn fixed_environment_drops_injection_and_pins_temp_and_search_path() {
        let values=[("SSLKEYLOGFILE","evil"),("PYTHONPATH","evil"),("REQUESTS_CA_BUNDLE","evil"),("SSL_CERT_FILE","evil"),("DOTVOICE_CORE","evil"),("PATH","evil"),("TEMP","evil"),("LOCALAPPDATA","user")].map(|(k,v)|(k.into(),v.into()));
        let block=core_environment(Path::new(r"C:\Protected\Temp"),Path::new(r"C:\Windows\System32"),Path::new(r"C:\Windows"),values);
        let text=String::from_utf16_lossy(&block);
        assert!(!text.contains("evil"));assert!(text.contains(r"TEMP=C:\Protected\Temp"));assert!(text.contains(r"PATH=C:\Windows\System32;C:\Windows"));assert!(text.contains("LOCALAPPDATA=user"));assert!(block.ends_with(&[0,0]));
        assert_eq!(quote("a\\\"b\\"),"\"a\\\\\\\"b\\\\\"");
    }
    /// The core's stdin as Core::start makes it (nonblocking), and its reading end.
    fn stdin_pair()->(File,BufReader<File>) {
        unsafe {
            let (mut read,mut write)=(null_mut(),null_mut());
            assert_ne!(CreatePipe(&mut read,&mut write,null(),65536),0);
            assert_ne!(SetNamedPipeHandleState(write,&PIPE_NOWAIT,null(),null()),0);
            (File::from_raw_handle(write),BufReader::new(File::from_raw_handle(read)))
        }
    }

    struct Relayed {outcome:Result<Value,String>,token:Option<String>,looks:usize}
    /// `converse` between a real pipe and a stand-in core: the interface's end, the core's stdin,
    /// the way in for the core's words, and the relay itself.
    fn relaying(tag:&str,failed:bool)->(File,BufReader<File>,mpsc::SyncSender<Turn>,std::thread::JoinHandle<Relayed>) {
        let (mut server,client)=agent_pipe::connected_pair(tag);
        let (mut stdin,heard)=stdin_pair();
        let (send,recv)=mpsc::sync_channel(QUEUE_LIMIT);
        let core=send.clone();
        let relay=std::thread::spawn(move||{
            listen(&server,send).unwrap();
            let looks=std::cell::Cell::new(0usize);
            let mut token=None;
            let outcome=converse(&mut server,&mut stdin,&recv,&AtomicBool::new(failed),||false,||{looks.set(looks.get()+1);false},&mut token);
            Relayed {outcome,token,looks:looks.get()}
        });
        (client,heard,core,relay)
    }

    fn heard(core:&mut BufReader<File>)->Value {
        let mut line=String::new();core.read_line(&mut line).unwrap();
        serde_json::from_str(&line).unwrap()
    }

    #[test]
    fn the_relay_sleeps_until_either_side_speaks_and_passes_everything_on_in_order() {
        let second=Duration::from_secs(2);
        let (mut ui,mut stdin,core,relay)=relaying("Relay",false);
        std::thread::sleep(Duration::from_millis(400));   // nobody speaks: 0.14.13 looked some 25 times here
        for n in 0..200 {core.send(Turn::Core(json!({"event":"level","data":n}))).unwrap();}
        for n in 0..200 {assert_eq!(agent_pipe::read_frame(&mut ui,second).unwrap()["data"],n);}
        for n in 1..=20 {
            agent_pipe::write_frame(&mut ui,&json!({"id":n,"method":"snapshot","params":{}})).unwrap();
            assert_eq!(heard(&mut stdin)["id"],n);
            core.send(Turn::Core(json!({"id":n,"result":{}}))).unwrap();
            assert_eq!(agent_pipe::read_frame(&mut ui,second).unwrap()["id"],n);
        }
        // Not one of the core's methods: refused here, the core never hears of it.
        agent_pipe::write_frame(&mut ui,&json!({"id":77,"method":"open_url","params":{}})).unwrap();
        let refused=agent_pipe::read_frame(&mut ui,second).unwrap();
        assert!(refused["id"]==77&&refused["error"].is_string(),"{refused}");
        agent_pipe::write_frame(&mut ui,&json!({"id":78,"method":"shutdown","params":{}})).unwrap();
        let relayed=relay.join().unwrap();
        assert_eq!(relayed.outcome,Ok(json!(78)));
        assert_eq!(relayed.token,None);
        // One look per message (200 + 20 requests + 20 answers + 2), none while nobody spoke.
        assert!(relayed.looks<=244,"{} looks",relayed.looks);
    }

    #[test]
    fn no_more_requests_than_the_queue_holds_wait_for_the_core() {
        let second=Duration::from_secs(2);
        let (mut ui,_stdin,core,relay)=relaying("Busy",false);
        for n in 0..=QUEUE_LIMIT {agent_pipe::write_frame(&mut ui,&json!({"id":n,"method":"snapshot","params":{}})).unwrap();}
        let busy=agent_pipe::read_frame(&mut ui,second).unwrap();
        assert_eq!(busy["id"],QUEUE_LIMIT);assert!(busy["error"].as_str().unwrap().contains("正忙"));
        core.send(Turn::Core(json!({"id":0,"result":1}))).unwrap();
        assert_eq!(agent_pipe::read_frame(&mut ui,second).unwrap()["result"],1);
        agent_pipe::write_frame(&mut ui,&json!({"id":900,"method":"elevation_maintenance","params":{"enabled":true,"token":"lease"}})).unwrap();
        let relayed=relay.join().unwrap();
        assert_eq!((relayed.outcome,relayed.token.as_deref()),(Ok(json!(900)),Some("lease")));
    }

    #[test]
    fn the_relay_ends_at_once_when_either_side_is_gone() {
        let soon=Duration::from_secs(2);
        // The interface closed (or was ended): its pipe says so, not a look every so often.
        let (ui,_stdin,_core,relay)=relaying("Left",false);
        std::thread::sleep(Duration::from_millis(50));
        let started=std::time::Instant::now();drop(ui);
        assert!(relay.join().unwrap().outcome.unwrap_err().contains("断开"));
        assert!(started.elapsed()<soon,"{:?}",started.elapsed());
        // The core ended: the interface is told.
        let (mut ui,_stdin,core,relay)=relaying("CoreLeft",false);
        let started=std::time::Instant::now();core.send(Turn::CoreClosed).unwrap();
        assert_eq!(agent_pipe::read_frame(&mut ui,soon).unwrap()["event"],"core_exit");
        assert!(relay.join().unwrap().outcome.unwrap_err().contains("核心已退出"));
        assert!(started.elapsed()<soon,"{:?}",started.elapsed());
        // The core said something no frame may be.
        let (_ui,_stdin,core,relay)=relaying("Broken",true);
        core.send(Turn::CoreClosed).unwrap();
        assert!(relay.join().unwrap().outcome.unwrap_err().contains("输出超限"));
    }

    #[test]
    fn a_real_cores_words_and_its_end_come_through_the_relay() {
        let (mut core,_witness,_output)=disposable_stdio_core();
        let (_turns,recv,failed)=relay(&mut core);
        agent_pipe::write_frame(&mut core.stdin,&json!({"id":null,"method":"shutdown","params":{}})).unwrap();
        let second=Duration::from_secs(5);
        assert!(matches!(recv.recv_timeout(second),Ok(Turn::Core(message)) if message["cleanup_complete"]==true));
        assert!(matches!(recv.recv_timeout(second),Ok(Turn::CoreClosed)),"the end of its output is a turn of its own");
        assert!(!failed.load(Ordering::SeqCst));
    }

    #[test]
    fn real_anonymous_input_pipe_is_nonblocking_and_stops_at_its_write_deadline() {
        unsafe {
            let (mut read,mut write)=(null_mut(),null_mut());
            assert_ne!(CreatePipe(&mut read,&mut write,null(),4096),0);
            let _read=Handle(read);
            let mut write=File::from_raw_handle(write);
            assert_ne!(SetNamedPipeHandleState(write.as_raw_handle(),&PIPE_NOWAIT,null(),null()),0,"{}",std::io::Error::last_os_error());
            let started=std::time::Instant::now();
            let error=agent_pipe::write_frame_with_timeout(&mut write,&json!({"data":"x".repeat(65536)}),Duration::from_millis(120)).unwrap_err();
            assert!(error.contains("超时"),"{error}");
            assert!(started.elapsed()<Duration::from_secs(2),"the full core stdin must not block the agent");
        }
    }
    #[test]
    fn real_job_close_ends_a_disposable_child_before_any_core_can_be_orphaned() {
        // Match the production CREATE_SUSPENDED -> assign -> resume ordering. This child is
        // only cmd.exe running an inert loop; no DotVoice executable or task is touched.
        struct DisposableChild(Handle);
        impl Drop for DisposableChild {
            fn drop(&mut self) {
                unsafe {
                    if WaitForSingleObject(self.0.0,0)!=WAIT_OBJECT_0 {
                        TerminateProcess(self.0.0,1);
                        WaitForSingleObject(self.0.0,5000);
                    }
                }
            }
        }
        unsafe {
            let job=Handle(CreateJobObjectW(null(),null()));
            assert!(!job.0.is_null(),"{}",std::io::Error::last_os_error());
            let mut limit:JOBOBJECT_EXTENDED_LIMIT_INFORMATION=std::mem::zeroed();
            limit.BasicLimitInformation.LimitFlags=JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            assert_ne!(SetInformationJobObject(job.0,JobObjectExtendedLimitInformation,
                (&limit as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),std::mem::size_of_val(&limit) as u32),0,
                "{}",std::io::Error::last_os_error());
            let exe=crate::elevation::windows_folder(true).join("cmd.exe");
            let mut command=agent_pipe::wide(&format!("{} /D /Q /C \"for /L %n in (1,0,2) do @rem DotVoice disposable job fixture\"",quote(&exe.to_string_lossy())));
            let mut startup:STARTUPINFOW=std::mem::zeroed();
            startup.cb=std::mem::size_of::<STARTUPINFOW>() as u32;
            let mut process:PROCESS_INFORMATION=std::mem::zeroed();
            assert_ne!(CreateProcessW(agent_pipe::wide(&exe.to_string_lossy()).as_ptr(),command.as_mut_ptr(),
                null(),null(),0,CREATE_NO_WINDOW|CREATE_SUSPENDED,null(),null(),&startup,&mut process),0,
                "{}",std::io::Error::last_os_error());
            let child=DisposableChild(Handle(process.hProcess));
            let thread=Handle(process.hThread);
            assert_eq!(WaitForSingleObject(child.0.0,0),WAIT_TIMEOUT,"the fixture must start suspended");
            assert_ne!(AssignProcessToJobObject(job.0,child.0.0),0,"{}",std::io::Error::last_os_error());
            assert_ne!(ResumeThread(thread.0),u32::MAX,"{}",std::io::Error::last_os_error());
            assert_eq!(WaitForSingleObject(child.0.0,50),WAIT_TIMEOUT,"the fixture must still be alive before closing its job");
            drop(job);
            assert_eq!(WaitForSingleObject(child.0.0,5000),WAIT_OBJECT_0,"closing the agent's exclusive job must end its owned child");
        }
    }
}
