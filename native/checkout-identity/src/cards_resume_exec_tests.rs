use super::{CardResumeExec, MORU_INSTALL_HINT};
use std::{
    ffi::OsStr,
    fs,
    io::ErrorKind,
    os::unix::fs::PermissionsExt,
    path::Path,
};

fn write_executable(path: &Path, body: &str) {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).unwrap();
    }
    fs::write(path, body).unwrap();
    let mut perms = fs::metadata(path).unwrap().permissions();
    perms.set_mode(0o700);
    fs::set_permissions(path, perms).unwrap();
}

#[test]
fn resolve_launcher_checks_explicit_then_local_then_path() {
    let root = std::env::temp_dir().join(format!("moru-resolve-launcher-{}", std::process::id()));
    let _ = fs::remove_dir_all(&root);
    let explicit = root.join("explicit-moru");
    let home = root.join("home");
    let local = home.join(".local/bin/moru");
    let path_dir = root.join("path-bin");
    let path_bin = path_dir.join("moru");
    write_executable(&explicit, "#!/bin/sh\n");
    write_executable(&local, "#!/bin/sh\n");
    write_executable(&path_bin, "#!/bin/sh\n");

    let padded_explicit = format!(" {} ", explicit.display());
    assert_eq!(
        CardResumeExec::resolve_launcher(
            Some(OsStr::new(&padded_explicit)),
            Some(home.as_os_str()),
            Some(path_dir.as_os_str()),
        ),
        Some(fs::canonicalize(&explicit).unwrap())
    );
    assert_eq!(
        CardResumeExec::resolve_launcher(
            Some(OsStr::new("")),
            Some(home.as_os_str()),
            Some(path_dir.as_os_str()),
        ),
        Some(fs::canonicalize(&local).unwrap())
    );
    assert_eq!(
        CardResumeExec::resolve_launcher(
            None,
            Some(root.join("no-home").as_os_str()),
            Some(path_dir.as_os_str()),
        ),
        Some(fs::canonicalize(&path_bin).unwrap())
    );
    assert_eq!(
        CardResumeExec::resolve_launcher(
            None,
            Some(root.join("no-home").as_os_str()),
            Some(OsStr::new("")),
        ),
        None
    );
    let _ = fs::remove_dir_all(&root);
}

#[test]
fn missing_launcher_refuses_before_spawn_with_clear_message() {
    let root = std::env::temp_dir().join(format!("moru-missing-launcher-{}", std::process::id()));
    let _ = fs::remove_dir_all(&root);
    fs::create_dir_all(&root).unwrap();
    let error = CardResumeExec::spawn_with_env(
        &root,
        "01a0f571-0366-7863-ba96-0a9aa4ddf9fc",
        Some(OsStr::new("")),
        Some(root.join("no-home").as_os_str()),
        Some(OsStr::new("")),
    )
    .unwrap_err();
    assert_eq!(error.kind(), ErrorKind::NotFound);
    assert_eq!(error.raw_os_error(), None);
    assert_eq!(error.to_string(), MORU_INSTALL_HINT);
    let _ = fs::remove_dir_all(&root);
}

#[test]
fn spawn_uses_moru_launcher_with_harness_and_resume_argv() {
    let root = std::env::temp_dir().join(format!("moru-spawn-argv-{}", std::process::id()));
    let _ = fs::remove_dir_all(&root);
    let project = root.join("project");
    fs::create_dir_all(&project).unwrap();
    let record = root.join("argv.txt");
    let fake_moru = root.join("bin/moru");
    write_executable(
        &fake_moru,
        &format!(
            "#!/bin/sh\nprintf '%s\\n' \"$PWD\" \"$@\" > '{}'\n",
            record.display()
        ),
    );
    let session = "01a0f571-0366-7863-ba96-0a9aa4ddf9fc";
    let mut child = CardResumeExec::spawn_with_env(
        &project,
        session,
        Some(fake_moru.as_os_str()),
        None,
        None,
    )
    .unwrap();
    let status = child.wait().unwrap();
    assert!(status.success());
    let recorded = fs::read_to_string(&record).unwrap();
    let lines: Vec<&str> = recorded.lines().collect();
    let canonical_project = fs::canonicalize(&project).unwrap();
    assert_eq!(
        lines,
        vec![
            canonical_project.to_str().unwrap(),
            "codex",
            "--harness",
            "--",
            "resume",
            session,
        ]
    );
    let _ = fs::remove_dir_all(&root);
}

#[test]
fn absent_fd_directory_falls_back_to_live_descriptor_scan_without_changing_flags() {
    use std::{
        fs,
        os::{
            fd::{AsRawFd, FromRawFd, OwnedFd},
            unix::net::UnixStream,
        },
    };
    let (reader, _writer) = UnixStream::pair().unwrap();
    let fd = reader.as_raw_fd();
    let duplicate = unsafe { libc::dup(fd) };
    assert!(duplicate >= 3);
    let duplicate = unsafe { OwnedFd::from_raw_fd(duplicate) };
    let original_flags = unsafe { libc::fcntl(fd, libc::F_GETFD) };
    let duplicate_flags = unsafe { libc::fcntl(duplicate.as_raw_fd(), libc::F_GETFD) };
    assert_ne!(original_flags & libc::FD_CLOEXEC, 0);
    assert_eq!(duplicate_flags & libc::FD_CLOEXEC, 0);
    let root = std::env::temp_dir().join(format!("moru-no-fd-directory-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let result = CardResumeExec::descriptors_from(&root.join("absent"));
    fs::remove_dir(&root).unwrap();
    let descriptors = result.unwrap();
    assert!(descriptors.contains(&fd));
    assert!(descriptors.contains(&duplicate.as_raw_fd()));
    assert!(descriptors.iter().all(|fd| *fd >= 3));
    assert_eq!(unsafe { libc::fcntl(fd, libc::F_GETFD) }, original_flags);
    assert_eq!(
        unsafe { libc::fcntl(duplicate.as_raw_fd(), libc::F_GETFD) },
        duplicate_flags
    );
}

#[test]
fn brute_force_limit_matches_sysconf_sentinel_and_keeps_the_full_representable_range() {
    assert_eq!(CardResumeExec::scan_limit(-1), 256);
    assert_eq!(CardResumeExec::scan_limit(4096), 4096);
    assert_eq!(CardResumeExec::scan_limit(0), 0);
    assert_eq!(
        CardResumeExec::scan_limit(libc::c_long::MAX),
        libc::c_int::MAX as libc::c_long + 1
    );
}
