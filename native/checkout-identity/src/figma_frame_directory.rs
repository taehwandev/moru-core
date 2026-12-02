//! Owner: enumerate immediate smoke bundle entries from anchored directory handles.
//! Allowed imports: read-only directory descriptors and POSIX enumeration.
//! Forbidden imports: writes, following directory links, recursion and providers.
//! Callers/tests: Figma frame discovery and offline smoke fixtures.
use crate::atomic_sibling::AtomicSibling;
use std::{
    ffi::CStr,
    fs::File,
    io,
    mem::MaybeUninit,
    os::fd::{AsRawFd, IntoRawFd},
};

pub(super) fn names(root: &File, directory: &CStr) -> Option<Vec<String>> {
    let child = match AtomicSibling::open_relative_result(
        root,
        directory,
        libc::O_RDONLY | libc::O_DIRECTORY,
    ) {
        Ok(child) => child,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Some(Vec::new()),
        Err(error) if error.raw_os_error() == Some(libc::ENOTDIR) => {
            return is_regular_file(root, directory).then(Vec::new);
        }
        Err(_) => return None,
    };
    let fd = child.into_raw_fd();
    let reader = unsafe { libc::fdopendir(fd) };
    if reader.is_null() {
        unsafe { libc::close(fd) };
        return None;
    }
    let result = read_names(reader);
    unsafe { libc::closedir(reader) };
    result
}

fn is_regular_file(root: &File, name: &CStr) -> bool {
    let mut entry = MaybeUninit::<libc::stat>::uninit();
    let result = unsafe {
        libc::fstatat(
            root.as_raw_fd(),
            name.as_ptr(),
            entry.as_mut_ptr(),
            libc::AT_SYMLINK_NOFOLLOW,
        )
    };
    result == 0 && unsafe { entry.assume_init() }.st_mode & libc::S_IFMT == libc::S_IFREG
}

fn read_names(reader: *mut libc::DIR) -> Option<Vec<String>> {
    let mut names = Vec::new();
    loop {
        #[cfg(target_os = "macos")]
        let errno = unsafe { libc::__error() };
        #[cfg(target_os = "linux")]
        let errno = unsafe { libc::__errno_location() };
        unsafe { *errno = 0 };
        let entry = unsafe { libc::readdir(reader) };
        if entry.is_null() {
            return (unsafe { *errno } == 0).then_some(names);
        }
        let name = unsafe { CStr::from_ptr((*entry).d_name.as_ptr()) }
            .to_str()
            .ok()?;
        if name != "." && name != ".." {
            if names.len() == 4096 {
                return None;
            }
            names.push(name.to_owned());
        }
    }
}
