//! One acting client at a time. GNOME gives a key combination to one
//! shortcut session only, yet tells a second session its bind succeeded, so
//! a second client could act while Stop reaches only the first. The lock is
//! a flock on a file in the user's runtime directory: it goes away with the
//! process, even after a crash.

use std::fs::File;
use std::os::fd::AsRawFd;
use std::path::{Path, PathBuf};

/// Held for the life of the client.
#[derive(Debug)]
pub struct Instance(#[allow(dead_code)] File);

const FILE: &str = "cachivache-client.lock";

pub fn claim() -> Result<Instance, String> {
    let dir = match std::env::var_os("XDG_RUNTIME_DIR").filter(|d| !d.is_empty()) {
        Some(d) => PathBuf::from(d),
        None => private_temp_dir()?,
    };
    claim_in(&dir)
}

/// Without a runtime directory: a folder of this user's own in the temp
/// directory (mode 700, owned by us), never a lock file shared with others.
fn private_temp_dir() -> Result<PathBuf, String> {
    use std::os::unix::fs::{DirBuilderExt, MetadataExt};
    // SAFETY: getuid has no preconditions.
    let uid = unsafe { libc::getuid() };
    let dir = std::env::temp_dir().join(format!("cachivache-{uid}"));
    let _ = std::fs::DirBuilder::new().mode(0o700).create(&dir);
    let m = std::fs::symlink_metadata(&dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    if !m.is_dir() || m.uid() != uid || m.mode() & 0o077 != 0 {
        return Err(format!("{} is not a private folder of this user", dir.display()));
    }
    Ok(dir)
}

pub fn claim_in(dir: &Path) -> Result<Instance, String> {
    use std::os::unix::fs::OpenOptionsExt;
    let path = dir.join(FILE);
    let f = std::fs::OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .mode(0o600)
        .open(&path)
        .map_err(|e| format!("{}: {e}", path.display()))?;
    // SAFETY: flock on a file descriptor this function owns.
    if unsafe { libc::flock(f.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
        return Err(
            "another Cachivache client is already running and holds the stop shortcut; \
                    close it first (Ctrl+C in its terminal)"
                .into(),
        );
    }
    Ok(Instance(f))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_second_client_is_refused_until_the_first_ends() {
        let d = std::env::temp_dir().join(format!("cv-instance-{}", std::process::id()));
        std::fs::create_dir_all(&d).unwrap();
        let first = claim_in(&d).unwrap();
        assert!(claim_in(&d).unwrap_err().contains("already running"));
        drop(first);
        // Another test forking a child can hold a copy of the descriptor
        // until that child execs (it is close-on-exec), so allow a moment.
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(2);
        while claim_in(&d).is_err() && std::time::Instant::now() < deadline {
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
        assert!(claim_in(&d).is_ok());
        let _ = std::fs::remove_dir_all(&d);
    }
}
