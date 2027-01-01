//! owner: releasing one held flock when its guard drops;
//! allowed imports: libc and std;
//! forbidden imports: lock acquisition policy, state readers and writers;
//! callers/tests: callback_state, gate_state, mailbox_state, stop_state and the test below;
//! verification: relock while an inherited descriptor is still open.
use std::{fs::File, os::fd::AsRawFd};

// Closing alone does not release a flock while another thread's fork still
// holds a copy of the descriptor until exec. Unlock so release is immediate.
pub(crate) struct LocalLock(pub(crate) File);

impl Drop for LocalLock {
    fn drop(&mut self) {
        // SAFETY: the descriptor is owned by this guard and still open.
        unsafe { libc::flock(self.0.as_raw_fd(), libc::LOCK_UN) };
    }
}

#[cfg(test)]
#[test]
fn dropped_lock_is_free_despite_an_inherited_descriptor() {
    let path = std::env::temp_dir().join(format!("local-lock-{}", std::process::id()));
    std::fs::write(&path, "").unwrap();
    let held = super::LocalState::lock(&path).unwrap();
    // A duplicate shares the open file description, as a fork does before exec.
    let inherited = held.0.try_clone().unwrap();
    assert!(super::LocalState::lock(&path).is_none());
    drop(held);
    assert!(super::LocalState::lock(&path).is_some());
    drop(inherited);
    std::fs::remove_file(path).unwrap();
}
