//! Ownership tests use disposable Python children, never the installed voice core or task.

use super::*;
use std::sync::Barrier;
use tauri::test::{mock_app, MockRuntime};
use windows_sys::Win32::Foundation::{CloseHandle, HANDLE, WAIT_OBJECT_0};
use windows_sys::Win32::System::Threading::{OpenProcess, WaitForSingleObject, PROCESS_SYNCHRONIZE};

const IDLE: &str = "import json, sys\nfor line in sys.stdin:\n    if json.loads(line)['method'] == 'shutdown': break";

struct Scratch(PathBuf);
impl Drop for Scratch {
    fn drop(&mut self) {
        let base = project_root().join("build").join("review-0.14.4").join("test-runtime").canonicalize().unwrap();
        let path = self.0.canonicalize().unwrap();
        assert!(path.starts_with(&base) && path != base, "only delete this test's verified workspace scratch directory");
        std::fs::remove_dir_all(path).unwrap();
    }
}

fn client(name: &str, script: &'static str) -> (Arc<CoreClient<MockRuntime>>, Arc<AtomicUsize>, tauri::App<MockRuntime>, Scratch) {
    let app = mock_app();
    let calls = Arc::new(AtomicUsize::new(0));
    let count = Arc::clone(&calls);
    let python = project_root().join(".venv").join("Scripts").join("python.exe");
    assert!(python.is_file(), "tests need the project's Python environment");
    let command = Box::new(move || {
        count.fetch_add(1, Ordering::SeqCst);
        let mut command = Command::new(&python);
        command.args(["-u", "-c", script]);
        Ok(command)
    });
    let runtime = project_root().join("build").join("review-0.14.4").join("test-runtime")
        .join(format!("client-{name}-{}-{}", std::process::id(), SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos()));
    std::fs::create_dir_all(&runtime).unwrap();
    let scratch = Scratch(runtime.clone());
    let core = CoreClient::with_command(app.handle().clone(), command, runtime, vec![], |_, _, _| {});
    (core, calls, app, scratch)
}

struct Process(HANDLE);
impl Process {
    fn current(core: &CoreClient<MockRuntime>) -> Self {
        let handle = unsafe { OpenProcess(PROCESS_SYNCHRONIZE, 0, core.process_id().unwrap()) };
        assert!(!handle.is_null(), "retain the disposable child's real process handle");
        Self(handle)
    }
    fn exited(&self) -> bool { unsafe { WaitForSingleObject(self.0, 0) == WAIT_OBJECT_0 } }
}
impl Drop for Process { fn drop(&mut self) { unsafe { CloseHandle(self.0); } } }

#[test]
fn a_forwarded_attach_after_a_refusal_never_restarts_the_core_or_starts_another_agent() {
    let (core, calls, _app, _scratch) = client("offer-after-refusal", IDLE);
    core.start().unwrap();
    wait_until(|| core.is_running());
    let pid = core.process_id();
    *AGENT_ERROR.lock().unwrap() = Some(crate::agent_pipe::VERSION_MISMATCH.into());
    let answered = core.accept_agent_offer();
    *AGENT_ERROR.lock().unwrap() = None;
    let unchanged = core.process_id() == pid && calls.load(Ordering::SeqCst) == 1 && !core.maintenance.load(Ordering::SeqCst);
    core.shutdown(Duration::from_secs(2));
    assert!(answered.is_ok());
    assert!(unchanged, "the local core keeps running; no maintenance switch, no second start");
}

fn wait_until(mut done: impl FnMut() -> bool) {
    let deadline = Instant::now() + Duration::from_secs(5);
    while !done() {
        assert!(Instant::now() < deadline, "disposable core did not reach the expected ownership state");
        std::thread::sleep(Duration::from_millis(10));
    }
}

#[test]
fn simultaneous_starts_own_exactly_one_real_child() {
    let (core, calls, _app, _scratch) = client("concurrent", IDLE);
    let barrier = Arc::new(Barrier::new(9));
    let mut workers = Vec::new();
    for _ in 0..8 {
        let (core, barrier) = (Arc::clone(&core), Arc::clone(&barrier));
        workers.push(std::thread::spawn(move || { barrier.wait(); core.spawn() }));
    }
    barrier.wait();
    for worker in workers { worker.join().unwrap().unwrap(); }
    assert_eq!(calls.load(Ordering::SeqCst), 1, "only the owner may create a child");
    let child = Process::current(&core);
    core.shutdown(Duration::from_secs(2));
    assert!(child.exited(), "shutdown proves the actual child exited");
}

#[test]
fn maintenance_waits_for_a_real_exit_and_blocks_every_start_until_resumed() {
    let (core, calls, _app, _scratch) = client("maintenance", IDLE);
    core.start().unwrap();
    let old = Process::current(&core);
    let pause = tauri::async_runtime::block_on(core.pause_for_maintenance()).unwrap();
    assert!(old.exited(), "a successful pause now means process exit, not a paused RPC reply");
    assert!(!core.is_running());
    assert!(core.spawn().is_err());
    assert!(core.restart().is_err());
    assert!(tauri::async_runtime::block_on(core.pause_for_maintenance()).is_err());
    assert_eq!(calls.load(Ordering::SeqCst), 1);
    pause.retain();
    core.resume_after_maintenance(false).unwrap();
    assert!(old.exited(), "the first child stays exited before the new owner starts");
    assert_eq!(calls.load(Ordering::SeqCst), 2);
    core.shutdown(Duration::from_secs(2));
}

#[test]
fn cancelling_maintenance_resumes_one_child_and_quitting_prevents_that_resume() {
    for quitting in [false, true] {
        let (core, calls, _app, _scratch) = client(if quitting { "cancel-quit" } else { "cancel" }, IDLE);
        core.start().unwrap();
        let old = Process::current(&core);
        let pause = tauri::async_runtime::block_on(core.pause_for_maintenance()).unwrap();
        assert!(old.exited());
        core.quitting.store(quitting, Ordering::SeqCst);
        drop(pause);
        wait_until(|| !core.maintenance.load(Ordering::SeqCst));
        if !quitting { wait_until(|| core.is_running()); }
        assert_eq!(calls.load(Ordering::SeqCst), if quitting { 1 } else { 2 });
        core.shutdown(Duration::from_secs(2));
    }
}

#[test]
fn a_local_stop_drains_queued_output_until_cleanup_finishes() {
    const CLEANUP: &str = "import json, sys\nfor line in sys.stdin:\n    if json.loads(line)['method'] == 'shutdown':\n        for _ in range(64): print(json.dumps({'event':'notice','data':'x' * 4096}), flush=True)\n        print('cleanup complete', file=sys.stderr, flush=True)\n        break";
    for maintenance in [false, true] {
        let (core, _, _app, _scratch) = client(if maintenance { "drain-maintenance" } else { "drain-quit" }, CLEANUP);
        core.start().unwrap();
        let child = Process::current(&core);
        if maintenance {
            core.maintenance.store(true, Ordering::SeqCst);
            core.stop_for_switch(Duration::from_secs(2), None).unwrap();
        } else {
            core.shutdown(Duration::from_secs(2));
        }
        assert!(child.exited());
        let log = std::fs::read_to_string(core.runtime.join("core.log")).unwrap();
        assert!(log.contains("cleanup complete"), "the core must finish cleanup itself, not be killed while stdout is blocked (maintenance={maintenance})");
    }
}

#[test]
fn a_waiting_event_reader_can_drain_when_shutdown_takes_ownership() {
    let (core, _, _app, _scratch) = client("reader-stop-race", IDLE);
    let owner = core.ownership.lock().unwrap();
    let reader = Arc::clone(&core);
    let (tx, rx) = std::sync::mpsc::channel();
    let worker = std::thread::spawn(move || { tx.send(reader.message_ownership().is_none()).unwrap(); });
    // It is a normal reader until a stop takes over, even if it began waiting earlier.
    assert!(rx.recv_timeout(Duration::from_millis(50)).is_err());
    core.quitting.store(true, Ordering::SeqCst);
    let draining = rx.recv_timeout(Duration::from_secs(1));
    drop(owner);
    worker.join().unwrap();
    assert_eq!(draining, Ok(true), "draining must not wait for the stopping owner to release its lock");
}

#[test]
fn a_hung_local_child_is_reaped_before_the_next_owner_starts() {
    let (core, calls, _app, _scratch) = client("hung", "import time\ntime.sleep(30)");
    core.start().unwrap();
    let old = Process::current(&core);
    core.maintenance.store(true, Ordering::SeqCst);
    core.stop_for_switch(Duration::from_millis(20), None).unwrap();
    assert!(old.exited(), "an unresponsive disposable child is killed and waited on");
    core.resume_after_maintenance(false).unwrap();
    assert_eq!(calls.load(Ordering::SeqCst), 2);
    assert!(old.exited());
    core.shutdown(Duration::from_millis(20));
}

#[test]
fn a_pending_exit_or_quit_never_creates_another_child() {
    let (core, calls, _app, _scratch) = client("unconfirmed", IDLE);
    core.exiting.store(1, Ordering::SeqCst);
    assert!(core.spawn().is_err(), "a reader still awaiting exit owns the old core");
    assert_eq!(calls.load(Ordering::SeqCst), 0);
    core.exiting.store(0, Ordering::SeqCst);
    core.shutdown(Duration::ZERO);
    assert!(core.spawn().is_err(), "queued/manual starts cannot resurrect a quitting UI");
    assert_eq!(calls.load(Ordering::SeqCst), 0);
}

#[test]
fn a_spawn_waiting_on_the_process_lock_cannot_bypass_maintenance() {
    let (core, calls, _app, _scratch) = client("gate-race", IDLE);
    let running = core.running.lock().unwrap();
    let worker = Arc::clone(&core);
    let (tx, rx) = std::sync::mpsc::channel();
    let spawn = std::thread::spawn(move || { tx.send(()).unwrap(); worker.spawn() });
    rx.recv_timeout(Duration::from_secs(2)).unwrap();
    std::thread::sleep(Duration::from_millis(50));
    core.maintenance.store(true, Ordering::SeqCst);
    drop(running);
    assert!(spawn.join().unwrap().is_err());
    assert_eq!(calls.load(Ordering::SeqCst), 0);
    core.shutdown(Duration::ZERO);
}

#[test]
fn administrator_requests_canonicalize_only_absent_or_null_params_and_bound_frames() {
    for request in [json!({"id":1,"method":"snapshot"}), json!({"id":2,"method":"snapshot","params":null})] {
        let canonical = agent_message(&request).unwrap();
        assert_eq!(canonical["params"], json!({}));
        assert_eq!(canonical["id"], request["id"]);
        assert_eq!(canonical["method"], request["method"]);
    }
    let object = json!({"id":3,"method":"prefs_set","params":{"patch":{"general":{"run_elevated":true}}}});
    assert_eq!(agent_message(&object).unwrap(), object);
    for params in [json!([]), json!([1]), json!(true), json!(1), json!("value")] {
        assert!(agent_message(&json!({"id":4,"method":"snapshot","params":params})).is_err());
    }
    let large = json!({"id":5,"method":"prefs_set","params":{"text":"x".repeat(MAX_LINE)}});
    assert_eq!(agent_message(&large).unwrap_err(), TOO_LARGE);
}

#[test]
fn local_url_policy_matches_the_core_help_whitelist_and_rejects_other_targets() {
    let source = include_str!("../../../bridge/core.py");
    let start = source.find("HELP_URLS = (").unwrap();
    let list = &source[start..source[start..].find("\n)").unwrap() + start];
    let help = list.lines().skip(1).map(|line| line.trim().trim_matches(',').trim_matches('\'')).collect::<Vec<_>>();
    assert_eq!(help.len(), 4, "a changed core whitelist requires a matching UI policy review");
    for url in help { assert!(allowed_url(url), "the ordinary UI must open the core's help page {url}"); }
    for url in ["https://github.com/", "https://github.com/example/project/releases/tag/v1"] { assert!(allowed_url(url)); }
    for url in ["http://github.com/example", "https://github.com.evil.example/", "https://github.com@evil.example/", "file:///C:/Windows", "javascript:alert(1)", "https://console.volcengine.com/other", "https://example.com/"] {
        assert!(!allowed_url(url), "must not open {url}");
    }
}

#[test]
fn ui_error_logging_stays_in_the_ordinary_clients_fixed_runtime() {
    let (core, calls, _app, _scratch) = client("ui-log", IDLE);
    let params = json!({"where":"renderer","detail":"first\nsecond\rthird","path":"C:/must-not-be-used"});
    assert_eq!(core.local_ui_call("log_ui_error", &params).unwrap().unwrap(), json!({"ok":true}));
    let log = std::fs::read_to_string(core.runtime.join("ui-errors.log")).unwrap();
    assert!(log.contains("[renderer] first | second | third"));
    assert!(!log.contains("must-not-be-used"));
    assert!(core.local_ui_call("snapshot", &json!({})).is_none(), "business calls remain on the core transport");
    assert!(core.local_ui_call("open_url", &json!({"url":"file:///C:/Windows"})).unwrap().unwrap().get("error").is_some());
    assert_eq!(calls.load(Ordering::SeqCst), 0, "local UI helpers need no core process");
}
