//! `volume` lines: the default audio output through PipeWire's `wpctl`
//! (WirePlumber). Plain std, so it also builds in the Windows cross-check.
//!
//! The level is capped at 100% (`-l 1.0`): a step never pushes past it.

use std::ffi::OsString;
use std::io::Read;
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use freefall_client_core::lines::Volume;

/// `wpctl` answers at once; anything slower is killed and reported, so a
/// late call can never change the volume after the step has failed.
const WPCTL_WAIT: Duration = Duration::from_secs(2);
const SINK: &str = "@DEFAULT_AUDIO_SINK@";

#[derive(Debug, Clone)]
pub struct Wpctl {
    program: PathBuf,
    wait: Duration,
}

impl Default for Wpctl {
    fn default() -> Self {
        Wpctl {
            program: "wpctl".into(),
            wait: WPCTL_WAIT,
        }
    }
}

/// The `wpctl` arguments for `change`.
pub fn wpctl_args(change: Volume) -> Vec<OsString> {
    let args: Vec<String> = match change {
        Volume::Set(n) => vec![
            "set-volume".into(),
            "-l".into(),
            "1.0".into(),
            SINK.into(),
            format!("{n}%"),
        ],
        Volume::Step(n) => vec![
            "set-volume".into(),
            "-l".into(),
            "1.0".into(),
            SINK.into(),
            format!("{}%{}", n.unsigned_abs(), if n > 0 { '+' } else { '-' }),
        ],
        Volume::Mute(on) => vec!["set-mute".into(), SINK.into(), if on { "1" } else { "0" }.into()],
    };
    args.into_iter().map(OsString::from).collect()
}

impl Wpctl {
    pub fn with_program(program: impl Into<PathBuf>) -> Self {
        Wpctl {
            program: program.into(),
            wait: WPCTL_WAIT,
        }
    }

    /// How long `apply` waits before killing `wpctl` (tests shorten it).
    pub fn with_wait(mut self, wait: Duration) -> Self {
        self.wait = wait;
        self
    }

    pub fn apply(&self, change: Volume) -> Result<&'static str, String> {
        let mut child = Command::new(&self.program)
            .args(wpctl_args(change))
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|e| format!("volume_failed: could not run wpctl: {e}"))?;
        let start = Instant::now();
        loop {
            match child.try_wait() {
                Ok(Some(st)) if st.success() => return Ok("wpctl"),
                Ok(Some(st)) => {
                    let mut err = String::new();
                    if let Some(mut e) = child.stderr.take() {
                        let _ = e.by_ref().take(300).read_to_string(&mut err);
                    }
                    let err = err.trim();
                    return Err(format!(
                        "volume_failed: wpctl exited with {st}{}{err}",
                        if err.is_empty() { "" } else { ": " }
                    ));
                }
                Err(e) => return Err(format!("volume_failed: wpctl: {e}")),
                Ok(None) if start.elapsed() >= self.wait => {
                    // Kill and reap before reporting: a call left running
                    // could still change the volume after Stop.
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err(format!(
                        "volume_failed: wpctl did not answer in {} ms",
                        self.wait.as_millis()
                    ));
                }
                Ok(None) => std::thread::sleep(Duration::from_millis(5)),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(change: Volume) -> Vec<String> {
        wpctl_args(change)
            .into_iter()
            .map(|a| a.into_string().unwrap())
            .collect()
    }

    #[test]
    fn volume_lines_become_capped_wpctl_calls_on_the_default_output() {
        assert_eq!(args(Volume::Set(30)), ["set-volume", "-l", "1.0", SINK, "30%"]);
        assert_eq!(args(Volume::Set(0)), ["set-volume", "-l", "1.0", SINK, "0%"]);
        assert_eq!(args(Volume::Step(10)), ["set-volume", "-l", "1.0", SINK, "10%+"]);
        assert_eq!(args(Volume::Step(-100)), ["set-volume", "-l", "1.0", SINK, "100%-"]);
        assert_eq!(args(Volume::Mute(true)), ["set-mute", SINK, "1"]);
        assert_eq!(args(Volume::Mute(false)), ["set-mute", SINK, "0"]);
    }

    #[cfg(unix)]
    #[test]
    fn runs_wpctl_and_reports_its_failures() {
        use std::os::unix::fs::PermissionsExt;
        let dir = std::env::temp_dir().join(format!("freefall-wpctl-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let script = |name: &str, body: &str| {
            let p = dir.join(name);
            std::fs::write(&p, format!("#!/bin/sh\n{body}\n")).unwrap();
            std::fs::set_permissions(&p, std::fs::Permissions::from_mode(0o755)).unwrap();
            p
        };
        let log = dir.join("calls");
        let ok = script("ok", &format!("echo \"$@\" >> '{}'", log.display()));
        assert_eq!(Wpctl::with_program(&ok).apply(Volume::Step(-5)), Ok("wpctl"));
        assert_eq!(
            std::fs::read_to_string(&log).unwrap(),
            "set-volume -l 1.0 @DEFAULT_AUDIO_SINK@ 5%-\n"
        );
        let fail = script("fail", "echo 'Object not found' >&2; exit 1");
        let err = Wpctl::with_program(&fail).apply(Volume::Mute(true)).unwrap_err();
        assert!(
            err.starts_with("volume_failed: wpctl exited") && err.ends_with("Object not found"),
            "{err}"
        );
        let missing = Wpctl::with_program(dir.join("missing"))
            .apply(Volume::Set(1))
            .unwrap_err();
        assert!(missing.starts_with("volume_failed: could not run wpctl"), "{missing}");

        // A wpctl that hangs is killed: its late change never happens.
        let late = dir.join("late");
        let slow = script("slow", &format!("sleep 1; echo late > '{}'", late.display()));
        let err = Wpctl::with_program(&slow)
            .with_wait(Duration::from_millis(100))
            .apply(Volume::Set(50))
            .unwrap_err();
        assert_eq!(err, "volume_failed: wpctl did not answer in 100 ms");
        std::thread::sleep(Duration::from_millis(1500));
        assert!(!late.exists(), "a timed-out wpctl still acted");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
