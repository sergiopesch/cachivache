//! Running a short system tool (`wpctl`, `nmcli`) with a hard time limit.
//! Plain std, so it also builds in the Windows cross-check.

use std::ffi::OsString;
use std::io::Read;
use std::path::Path;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

/// A tool's listing is a few KB; anything past this is not one.
const MAX_OUTPUT: u64 = 256 * 1024;

/// Run `program args` and return what it printed. Killed and reaped after
/// `wait`, so a late call never acts after the step has reported failure.
/// Errors start with `prefix` (`volume_failed`, `wifi_failed`) and call the
/// tool `name`; a non-zero exit reads `{name} exited with exit status: N`.
/// `env` is set for the child only (such as `LC_ALL=C` for parsed output).
pub fn run(
    program: &Path,
    name: &str,
    args: &[OsString],
    env: &[(&str, &str)],
    wait: Duration,
    prefix: &str,
) -> Result<String, String> {
    run_until(program, name, args, env, wait, prefix, None).map_err(String::from)
}

/// Why a [`run_until`] call failed: the message for the brain, plus the
/// facts callers decide on (never parsed back out of the message).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Failure {
    /// The tool's exit code, when it exited on its own.
    pub code: Option<i32>,
    /// Our own time limit ran out (the call was killed).
    pub timed_out: bool,
    /// The tool was started, so it may have acted. False when Stop came
    /// first or it could not be run: nothing was sent, nothing to undo.
    pub started: bool,
    pub message: String,
}

impl From<Failure> for String {
    fn from(f: Failure) -> String {
        f.message
    }
}

fn fail(message: String) -> Failure {
    Failure {
        code: None,
        timed_out: false,
        started: true,
        message,
    }
}

fn not_started(message: String) -> Failure {
    Failure {
        started: false,
        ..fail(message)
    }
}

/// [`run`], also killed and reaped as soon as `stop` is set (the user
/// pressed Stop): the error then reads `{prefix}: {name} stopped`.
pub fn run_until(
    program: &Path,
    name: &str,
    args: &[OsString],
    env: &[(&str, &str)],
    wait: Duration,
    prefix: &str,
    stop: Option<&std::sync::atomic::AtomicBool>,
) -> Result<String, Failure> {
    let spawn = || {
        Command::new(program)
            .args(args)
            .envs(env.iter().copied())
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
    };
    // "Text file busy" (ETXTBSY) is transient: another thread's fork can
    // briefly hold a just-written executable open (tests write fake tools).
    let mut tries = 0;
    let stopped = || stop.is_some_and(|s| s.load(std::sync::atomic::Ordering::SeqCst));
    let mut child = loop {
        // Stop before the tool starts: never start it.
        if stopped() {
            return Err(not_started(format!("{prefix}: {name} stopped")));
        }
        match spawn() {
            Err(e) if e.raw_os_error() == Some(26) && tries < 5 => {
                tries += 1;
                std::thread::sleep(Duration::from_millis(20));
            }
            other => break other.map_err(|e| not_started(format!("{prefix}: could not run {name}: {e}")))?,
        }
    };
    // Drain stdout on the side so a long listing never blocks the child.
    let mut stdout = child.stdout.take().expect("piped");
    // Output that is cut off or not text is never handed on as if it were
    // the whole answer: a short listing can look like "nothing active".
    let reader = std::thread::spawn(move || -> Result<String, String> {
        let mut out = Vec::new();
        let read = stdout.by_ref().take(MAX_OUTPUT + 1).read_to_end(&mut out);
        let _ = std::io::copy(&mut stdout, &mut std::io::sink());
        read.map_err(|e| format!("could not read its output: {e}"))?;
        if out.len() as u64 > MAX_OUTPUT {
            return Err(format!("its output was longer than {} KiB", MAX_OUTPUT / 1024));
        }
        String::from_utf8(out).map_err(|_| "its output was not text".to_string())
    });
    let start = Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(st)) if st.success() => {
                let out = reader
                    .join()
                    .unwrap_or_else(|_| Err("its output reader failed".to_string()));
                return out.map_err(|why| Failure {
                    code: st.code(),
                    timed_out: false,
                    started: true,
                    message: format!("{prefix}: {name} succeeded but {why}"),
                });
            }
            Ok(Some(st)) => {
                let mut err = String::new();
                if let Some(mut e) = child.stderr.take() {
                    let _ = e.by_ref().take(300).read_to_string(&mut err);
                }
                let err = err.trim();
                return Err(Failure {
                    code: st.code(),
                    timed_out: false,
                    started: true,
                    message: format!(
                        "{prefix}: {name} exited with {st}{}{err}",
                        if err.is_empty() { "" } else { ": " }
                    ),
                });
            }
            Err(e) => return Err(fail(format!("{prefix}: {name}: {e}"))),
            Ok(None) if stopped() => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(fail(format!("{prefix}: {name} stopped")));
            }
            Ok(None) if start.elapsed() >= wait => {
                // Kill and reap before reporting: a call left running could
                // still act after Stop.
                let _ = child.kill();
                let _ = child.wait();
                return Err(Failure {
                    code: None,
                    timed_out: true,
                    started: true,
                    message: format!("{prefix}: {name} did not answer in {} ms", wait.as_millis()),
                });
            }
            Ok(None) => std::thread::sleep(Duration::from_millis(5)),
        }
    }
}

/// Set when a background worker has finished everything it does, undo
/// included. `cancel` waits on it (bounded), so the client never exits on
/// Stop while a rollback is still to be started.
#[derive(Clone, Default)]
pub struct Finished(std::sync::Arc<(std::sync::Mutex<bool>, std::sync::Condvar)>);

impl Finished {
    /// A guard for the worker: marks finished when dropped, on every path.
    pub fn guard(&self) -> FinishGuard {
        FinishGuard(self.clone())
    }

    /// Wait until the worker finished, at most `limit`. True if it did.
    pub fn wait(&self, limit: Duration) -> bool {
        let (lock, cv) = &*self.0;
        let done = lock.lock().unwrap_or_else(|e| e.into_inner());
        let (done, _) = cv
            .wait_timeout_while(done, limit, |d| !*d)
            .unwrap_or_else(|e| e.into_inner());
        *done
    }
}

pub struct FinishGuard(Finished);

impl Drop for FinishGuard {
    fn drop(&mut self) {
        let (lock, cv) = &*(self.0).0;
        *lock.lock().unwrap_or_else(|e| e.into_inner()) = true;
        cv.notify_all();
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    use std::sync::atomic::AtomicBool;

    #[test]
    fn output_that_is_cut_off_or_not_text_is_an_error() {
        use std::os::unix::fs::PermissionsExt;
        let dir = std::env::temp_dir().join(format!("freefall-tool-cap-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let cap = MAX_OUTPUT;
        let run = |body: String| {
            let prog = dir.join("tool");
            let _ = std::fs::remove_file(&prog);
            std::fs::write(&prog, format!("#!/bin/sh\n{body}\n")).unwrap();
            std::fs::set_permissions(&prog, std::fs::Permissions::from_mode(0o755)).unwrap();
            run_until(&prog, "tool", &[], &[], Duration::from_secs(5), "x_failed", None)
        };
        let a = |n: u64| format!("head -c {n} /dev/zero | tr '\\0' a");
        // Exactly the cap: whole, kept.
        assert_eq!(run(a(cap)).unwrap().len() as u64, cap);
        // A character split by the cap, and plain overflow.
        for body in [format!("{}; printf '\\303\\251'", a(cap - 1)), a(cap + 1)] {
            let err = run(body).unwrap_err();
            assert!(err.started && err.message.contains("longer than"), "{err:?}");
        }
        let err = run("printf 'ok\\377'".into()).unwrap_err();
        assert!(err.message.contains("not text"), "{err:?}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_tool_is_never_started_once_stop_is_set() {
        use std::os::unix::fs::PermissionsExt;
        let dir = std::env::temp_dir().join(format!("freefall-tool-stop-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let ran = dir.join("ran");
        let prog = dir.join("tool");
        std::fs::write(&prog, format!("#!/bin/sh\ntouch '{}'\n", ran.display())).unwrap();
        std::fs::set_permissions(&prog, std::fs::Permissions::from_mode(0o755)).unwrap();
        let stop = AtomicBool::new(true);
        let err = run_until(&prog, "tool", &[], &[], Duration::from_secs(2), "x_failed", Some(&stop)).unwrap_err();
        assert!(!err.started && err.message == "x_failed: tool stopped", "{err:?}");
        assert!(!ran.exists(), "the tool must not have run");
        // Without Stop it runs; a missing program is reported as not started.
        stop.store(false, std::sync::atomic::Ordering::SeqCst);
        assert!(run_until(&prog, "tool", &[], &[], Duration::from_secs(2), "x_failed", Some(&stop)).is_ok());
        assert!(ran.exists());
        let missing = run_until(
            &dir.join("nope"),
            "nope",
            &[],
            &[],
            Duration::from_secs(2),
            "x_failed",
            None,
        );
        assert!(!missing.unwrap_err().started);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
