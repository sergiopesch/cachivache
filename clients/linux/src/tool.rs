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
    let mut child = loop {
        match spawn() {
            Err(e) if e.raw_os_error() == Some(26) && tries < 5 => {
                tries += 1;
                std::thread::sleep(Duration::from_millis(20));
            }
            other => break other.map_err(|e| format!("{prefix}: could not run {name}: {e}"))?,
        }
    };
    // Drain stdout on the side so a long listing never blocks the child.
    let mut stdout = child.stdout.take().expect("piped");
    let reader = std::thread::spawn(move || {
        let mut out = String::new();
        let _ = stdout.by_ref().take(MAX_OUTPUT).read_to_string(&mut out);
        let _ = std::io::copy(&mut stdout, &mut std::io::sink());
        out
    });
    let start = Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(st)) if st.success() => return Ok(reader.join().unwrap_or_default()),
            Ok(Some(st)) => {
                let mut err = String::new();
                if let Some(mut e) = child.stderr.take() {
                    let _ = e.by_ref().take(300).read_to_string(&mut err);
                }
                let err = err.trim();
                return Err(format!(
                    "{prefix}: {name} exited with {st}{}{err}",
                    if err.is_empty() { "" } else { ": " }
                ));
            }
            Err(e) => return Err(format!("{prefix}: {name}: {e}")),
            Ok(None) if start.elapsed() >= wait => {
                // Kill and reap before reporting: a call left running could
                // still act after Stop.
                let _ = child.kill();
                let _ = child.wait();
                return Err(format!("{prefix}: {name} did not answer in {} ms", wait.as_millis()));
            }
            Ok(None) => std::thread::sleep(Duration::from_millis(5)),
        }
    }
}
