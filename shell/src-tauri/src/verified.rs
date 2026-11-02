//! A cheap re-check of the protected copy between full verifications.
//!
//! The agent runs the full Verify (every pinned hash, the whole ACL tree, the task) through
//! PowerShell, 3-6 s. It then records a fingerprint of the tree in its protected Temp. A later
//! start - the agent's own, or the ordinary UI deciding whether it may run the task - that finds
//! the same fingerprint uses that result instead, in a fraction of a second.
//!
//! The fingerprint covers every file and folder (Temp's contents excluded): its path, NTFS file
//! ID, attributes, size, and creation/write/change times. NTFS moves ChangeTime with any data or
//! security change - a DACL edit included (probed on this PC, 0.14.5) - and nobody picks a file
//! ID, so a replaced, rewritten or re-permissioned entry never matches. Only an elevated process
//! can write the record; a record or Temp folder whose ACL lets anyone else write is ignored.

use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::path::Path;
use std::ptr::{null, null_mut};
use windows_sys::Win32::Foundation::{CloseHandle, LocalFree, INVALID_HANDLE_VALUE};
use windows_sys::Win32::Security::Authorization::{ConvertSidToStringSidW, GetNamedSecurityInfoW, SE_FILE_OBJECT};
use windows_sys::Win32::Security::{GetAce, ACCESS_ALLOWED_ACE, ACL, ACE_HEADER, DACL_SECURITY_INFORMATION, INHERIT_ONLY_ACE, OWNER_SECURITY_INFORMATION, PSID};
use windows_sys::Win32::Storage::FileSystem::{
    CreateFileW, FileBasicInfo, GetFileInformationByHandle, GetFileInformationByHandleEx, BY_HANDLE_FILE_INFORMATION, FILE_ATTRIBUTE_REPARSE_POINT,
    FILE_BASIC_INFO, FILE_FLAG_BACKUP_SEMANTICS, FILE_FLAG_OPEN_REPARSE_POINT, FILE_READ_ATTRIBUTES, FILE_SHARE_DELETE, FILE_SHARE_READ,
    FILE_SHARE_WRITE, OPEN_EXISTING,
};

const RECORD: &str = "agent-verified.json";
const SCHEMA: u64 = 1;
const MAX_RECORD: u64 = 1 << 20;
/// FILE_GENERIC_READ | FILE_GENERIC_EXECUTE, plus their generic forms on inherit-only ACEs.
const READ_EXECUTE: u32 = 0x0012_00a9 | 0x8000_0000 | 0x2000_0000;
const TRUSTED: [&str; 3] = ["S-1-5-18", "S-1-5-32-544", "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"];

fn wide(path: &Path) -> Vec<u16> {
    use std::os::windows::ffi::OsStrExt;
    path.as_os_str().encode_wide().chain(Some(0)).collect()
}

/// One line per entry; None for a reparse point or anything Windows will not describe.
fn entry(root: &Path, path: &Path) -> Option<String> {
    let relative = path.strip_prefix(root).ok()?.to_string_lossy().to_lowercase();
    unsafe {
        let handle = CreateFileW(wide(path).as_ptr(), FILE_READ_ATTRIBUTES, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, null(), OPEN_EXISTING,
            FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, null_mut());
        if handle == INVALID_HANDLE_VALUE { return None; }
        let mut info: BY_HANDLE_FILE_INFORMATION = std::mem::zeroed();
        let mut basic: FILE_BASIC_INFO = std::mem::zeroed();
        let described = GetFileInformationByHandle(handle, &mut info) != 0
            && GetFileInformationByHandleEx(handle, FileBasicInfo, (&mut basic as *mut FILE_BASIC_INFO).cast(), std::mem::size_of::<FILE_BASIC_INFO>() as u32) != 0;
        CloseHandle(handle);
        if !described || info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT != 0 { return None; }
        let size = (u64::from(info.nFileSizeHigh) << 32) | u64::from(info.nFileSizeLow);
        Some(format!("{relative}|{:08x}|{:08x}{:08x}|{:x}|{size}|{}|{}|{}", info.dwVolumeSerialNumber, info.nFileIndexHigh, info.nFileIndexLow,
            info.dwFileAttributes, basic.CreationTime, basic.LastWriteTime, basic.ChangeTime))
    }
}

fn walk(root: &Path, folder: &Path, lines: &mut Vec<String>) -> Option<()> {
    lines.push(entry(root, folder)?);
    for item in std::fs::read_dir(folder).ok()? {
        let item = item.ok()?;
        let path = item.path();
        // The agent's own runtime folder changes on every start; its ACL is checked on its own.
        if folder == root && item.file_name().to_str().is_some_and(|name| name.eq_ignore_ascii_case("Temp")) { continue; }
        let kind = item.file_type().ok()?;
        if kind.is_symlink() { return None; }
        if kind.is_dir() { walk(root, &path, lines)?; } else { lines.push(entry(root, &path)?); }
    }
    Some(())
}

pub fn tree_fingerprint(root: &Path) -> Option<String> {
    let mut lines = Vec::new();
    walk(root, root, &mut lines)?;
    lines.sort();
    let mut hash = Sha256::new();
    for line in &lines { hash.update(line.as_bytes()); hash.update(b"\n"); }
    Some(hash.finalize().iter().map(|byte| format!("{byte:02x}")).collect())
}

fn sid_text(sid: PSID) -> Option<String> {
    unsafe {
        let mut text = null_mut();
        if ConvertSidToStringSidW(sid, &mut text) == 0 { return None; }
        let len = (0..).take_while(|&i| *text.add(i) != 0).count();
        let result = String::from_utf16_lossy(std::slice::from_raw_parts(text, len));
        LocalFree(text.cast());
        Some(result)
    }
}

/// Owned by SYSTEM, Administrators or TrustedInstaller, and no allow ACE that applies to this
/// object gives anyone else more than read/execute. Inherit-only ACEs shape future children
/// only, and the record is checked as a child of its own. Anything unexpected (null DACL, other
/// ACE types) counts as writable.
fn admin_only(path: &Path) -> bool {
    unsafe {
        let (mut owner, mut dacl, mut descriptor) = (null_mut(), null_mut::<ACL>(), null_mut());
        if GetNamedSecurityInfoW(wide(path).as_ptr(), SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
            &mut owner, null_mut(), &mut dacl, null_mut(), &mut descriptor) != 0 { return false; }
        let safe = (|| {
            if dacl.is_null() || !sid_text(owner).is_some_and(|sid| TRUSTED.contains(&sid.as_str())) { return false; }
            for index in 0..u32::from((*dacl).AceCount) {
                let mut ace = null_mut();
                if GetAce(dacl, index, &mut ace) == 0 { return false; }
                let header = &*(ace as *const ACE_HEADER);
                if u32::from(header.AceFlags) & INHERIT_ONLY_ACE != 0 { continue; }
                match header.AceType {
                    0 => {
                        let allowed = &*(ace as *const ACCESS_ALLOWED_ACE);
                        let sid = (&allowed.SidStart as *const u32).cast_mut().cast();
                        let Some(sid) = sid_text(sid) else { return false };
                        if !TRUSTED.contains(&sid.as_str()) && allowed.Mask & !READ_EXECUTE != 0 { return false; }
                    }
                    1 => {} // A deny ACE only takes rights away.
                    _ => return false,
                }
            }
            true
        })();
        LocalFree(descriptor);
        safe
    }
}

/// The agent's last full verification, if the tree is still exactly as it was then.
pub fn cached_copy(root: &Path) -> Option<Value> {
    let temp = root.join("Temp");
    let record = temp.join(RECORD);
    crate::protected::assert_no_reparse(&record, false).ok()?;
    if !admin_only(&temp) || !admin_only(&record) || std::fs::metadata(&record).ok()?.len() > MAX_RECORD { return None; }
    let saved: Value = serde_json::from_str(&std::fs::read_to_string(&record).ok()?).ok()?;
    if saved["schema"] != SCHEMA || saved["fingerprint"].as_str() != Some(tree_fingerprint(root)?.as_str()) { return None; }
    let copy = saved["copy"].clone();
    crate::protected::validate_agent_copy(&copy, root).ok()?;
    Some(copy)
}

/// Agent only, after a full Verify that `before` was taken ahead of: a tree that changed during
/// the check is not recorded.
pub fn record(root: &Path, before: Option<String>, copy: &Value) {
    let Some(before) = before else { return };
    if tree_fingerprint(root).as_deref() != Some(before.as_str()) || !crate::elevation::token().elevated { return; }
    let temp = root.join("Temp");
    let (pending, record) = (temp.join("agent-verified.tmp"), temp.join(RECORD));
    if crate::protected::assert_no_reparse(&pending, true).is_err() || crate::protected::assert_no_reparse(&record, true).is_err() { return; }
    let text = json!({"schema": SCHEMA, "fingerprint": before, "copy": copy}).to_string();
    if std::fs::write(&pending, text).is_ok() && std::fs::rename(&pending, &record).is_err() {
        let _ = std::fs::remove_file(&pending);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture(name: &str) -> std::path::PathBuf {
        let root = std::env::temp_dir().join(format!("dotvoice-verified-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(root.join("core").join("_internal")).unwrap();
        std::fs::create_dir_all(root.join("Temp")).unwrap();
        std::fs::write(root.join("DotVoice.exe"), b"exe").unwrap();
        std::fs::write(root.join("core").join("_internal").join("python312.dll"), b"dll").unwrap();
        root
    }

    #[test]
    fn the_fingerprint_ignores_temp_but_sees_every_other_change() {
        let root = fixture("changes");
        let first = tree_fingerprint(&root).unwrap();
        assert_eq!(tree_fingerprint(&root).unwrap(), first, "reading the tree changes nothing");
        // The agent writes and renames in Temp on every start.
        std::fs::write(root.join("Temp").join("session-state.tmp"), b"{}").unwrap();
        std::fs::rename(root.join("Temp").join("session-state.tmp"), root.join("Temp").join("session-state.json")).unwrap();
        assert_eq!(tree_fingerprint(&root).unwrap(), first, "Temp's contents are outside the fingerprint");
        // Same size and content, rewritten: the change time moves.
        std::thread::sleep(std::time::Duration::from_millis(20));
        std::fs::write(root.join("core").join("_internal").join("python312.dll"), b"dll").unwrap();
        let rewritten = tree_fingerprint(&root).unwrap();
        assert_ne!(rewritten, first);
        // A replacement with the same name and bytes is a new file ID.
        std::fs::remove_file(root.join("DotVoice.exe")).unwrap();
        std::fs::write(root.join("DotVoice.exe"), b"exe").unwrap();
        assert_ne!(tree_fingerprint(&root).unwrap(), rewritten);
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn a_dacl_edit_alone_changes_the_fingerprint() {
        let root = fixture("acl");
        let before = tree_fingerprint(&root).unwrap();
        let target = root.join("core").join("_internal").join("python312.dll");
        let status = std::process::Command::new(crate::elevation::windows_folder(true).join("icacls.exe"))
            .arg(&target).args(["/grant", "*S-1-5-32-545:(M)"]).stdout(std::process::Stdio::null()).status().unwrap();
        assert!(status.success());
        assert_ne!(tree_fingerprint(&root).unwrap(), before, "NTFS moves ChangeTime on a security change");
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn a_junction_inside_the_tree_has_no_fingerprint() {
        let root = fixture("junction");
        let outside = std::env::temp_dir().join(format!("dotvoice-verified-outside-{}", std::process::id()));
        std::fs::create_dir_all(&outside).unwrap();
        let status = std::process::Command::new(crate::elevation::windows_folder(true).join("cmd.exe"))
            .args(["/D", "/C", "mklink", "/J"]).arg(root.join("core").join("link")).arg(&outside)
            .stdout(std::process::Stdio::null()).status().unwrap();
        assert!(status.success());
        assert!(tree_fingerprint(&root).is_none());
        let _ = std::fs::remove_dir(root.join("core").join("link"));
        let _ = std::fs::remove_dir_all(&root);
        let _ = std::fs::remove_dir_all(&outside);
    }

    /// Read-only against the installed protected copy: `cargo test real_protected_tree -- --ignored --nocapture`.
    #[test]
    #[ignore]
    fn real_protected_tree_fingerprint_and_temp_acl() {
        let root = crate::protected::root().unwrap();
        let started = std::time::Instant::now();
        let first = tree_fingerprint(&root);
        let took = started.elapsed();
        assert!(first.is_some(), "an ordinary user can describe every protected entry");
        assert_eq!(tree_fingerprint(&root), first);
        println!("fingerprint {:?} in {took:?}; Temp admin-only: {}", first, admin_only(&root.join("Temp")));
        assert!(admin_only(&root.join("Temp")));
    }

    #[test]
    fn a_folder_the_user_owns_is_not_trusted_for_the_record() {
        // Test folders belong to the current (ordinary) user; only SYSTEM, Administrators or
        // TrustedInstaller ownership counts.
        let root = fixture("owner");
        assert!(!admin_only(&root.join("Temp")));
        assert!(cached_copy(&root).is_none());
        // Windows' own folder is owned by TrustedInstaller and read-only to users.
        assert!(admin_only(&crate::elevation::windows_folder(true)));
        let _ = std::fs::remove_dir_all(&root);
    }
}
