//! owner: Local calendar date for read-only memory CLI commands; allowed imports: std and libc;
//! forbidden imports: file reads, writes and providers;
//! callers/tests: context-bundle and experience-eval; verification: local-date and CLI parity fixtures.
pub(super) fn local_date() -> Option<String> {
    let seconds = unsafe { libc::time(std::ptr::null_mut()) };
    if seconds < 0 {
        return None;
    }
    let mut local = std::mem::MaybeUninit::<libc::tm>::uninit();
    // libc converts using the inherited local timezone, as date.today does.
    if unsafe { libc::localtime_r(&seconds, local.as_mut_ptr()) }.is_null() {
        return None;
    }
    let local = unsafe { local.assume_init() };
    let year = local.tm_year.checked_add(1900)?;
    let month = local.tm_mon.checked_add(1)?;
    (1..=9999)
        .contains(&year)
        .then(|| format!("{year:04}-{month:02}-{:02}", local.tm_mday))
}
