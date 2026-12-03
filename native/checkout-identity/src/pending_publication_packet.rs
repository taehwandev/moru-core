//! owner: S6 continuation packet bytes; allowed imports: bounded local file I/O and JSON transport;
//! forbidden imports: packet schema, binding policy, writes and publication decisions;
//! callers/tests: publication packet probe and Python pending-publication tests;
//! verification: Python validates the original packet text after a bounded descriptor read.

use serde_json::{json, Value};
use std::{
    fs::OpenOptions,
    io::Read,
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::{Component, Path},
};

pub(crate) struct PendingPublicationPacket;

impl PendingPublicationPacket {
    pub(crate) fn read(payload: &Value) -> Option<Value> {
        // Keep in sync with agent_continuation_packet.MAX_PACKET_BYTES.
        const MAX_BYTES: u64 = 24 * 1024;
        let path = Path::new(payload.get("path")?.as_str()?);
        if !path.is_absolute()
            || path.file_name()?.to_str()? != "continuation.json"
            || path.components().any(|part| part == Component::ParentDir)
            || crate::python_input_file::PythonInputFile::through_descriptor(path)
        {
            return None;
        }
        let file = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_NOCTTY)
            .open(path)
            .ok()?;
        let info = file.metadata().ok()?;
        if !info.is_file() || info.mode() & 0o077 != 0 || info.len() > MAX_BYTES {
            return None;
        }
        let mut bytes = Vec::new();
        file.take(MAX_BYTES + 1).read_to_end(&mut bytes).ok()?;
        if bytes.len() as u64 > MAX_BYTES {
            return None;
        }
        // Return the original text so Python retains its JSON decoding semantics.
        Some(json!({"text": String::from_utf8(bytes).ok()?}))
    }
}
