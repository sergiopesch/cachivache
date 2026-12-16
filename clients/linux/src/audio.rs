//! `volume` lines: the default audio output through PipeWire's `wpctl`
//! (WirePlumber). Plain std, so it also builds in the Windows cross-check.
//!
//! The level is capped at 100% (`-l 1.0`): a step never pushes past it.
//! `volume output "Name"` makes another output the default: the name is
//! matched against the sinks `wpctl status` lists (the names GNOME's sound
//! settings show), or a kind ("headphones", "speakers", "TV").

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

/// The `wpctl` arguments for a level or mute `change`; `None` for `Output`,
/// which first needs the sink list.
pub fn wpctl_args(change: &Volume) -> Option<Vec<OsString>> {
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
            format!("{}%{}", n.unsigned_abs(), if *n > 0 { '+' } else { '-' }),
        ],
        Volume::Mute(on) => vec!["set-mute".into(), SINK.into(), if *on { "1" } else { "0" }.into()],
        Volume::Output(_) => return None,
    };
    Some(args.into_iter().map(OsString::from).collect())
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

    pub fn apply(&self, change: &Volume) -> Result<&'static str, String> {
        match wpctl_args(change) {
            Some(args) => self.run(&args).map(|_| "wpctl"),
            None => match change {
                Volume::Output(name) => self.set_output(name),
                _ => unreachable!("only an output change has no direct wpctl call"),
            },
        }
    }

    /// `wpctl status`, pick the sink `name` means, `wpctl set-default` it.
    fn set_output(&self, name: &str) -> Result<&'static str, String> {
        let status = self.run(&["status".into()])?;
        let sinks = audio_sinks(&status);
        let id = pick_sink(&sinks, name, |id| {
            // Only kinds need this: is the sink a Bluetooth one?
            self.run(&["inspect".into(), id.to_string().into()])
                .is_ok_and(|out| out.contains("node.name = \"bluez_output"))
        })?;
        self.run(&["set-default".into(), id.to_string().into()])?;
        Ok("wpctl")
    }

    /// Run `wpctl args`, returning what it printed. Killed and reaped after
    /// `self.wait`: a late call never acts after the step has failed.
    fn run(&self, args: &[OsString]) -> Result<String, String> {
        let mut child = Command::new(&self.program)
            .args(args)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|e| format!("volume_failed: could not run wpctl: {e}"))?;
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

/// `wpctl status` is a few KB; anything past this is not a sink list.
const MAX_OUTPUT: u64 = 256 * 1024;

/// One audio output `wpctl status` lists.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Sink {
    pub id: u32,
    pub name: String,
    pub default: bool,
}

/// The sinks under `Audio`, from `wpctl status`. Lines look like
/// ` │  *   58. Ryzen HD Audio Controller Speaker [vol: 0.40]` (the star marks
/// the default). Video sinks and the `Settings` section are skipped.
pub fn audio_sinks(status: &str) -> Vec<Sink> {
    let mut sinks = Vec::new();
    let mut audio = false;
    let mut in_sinks = false;
    for line in status.lines() {
        if line.chars().next().is_some_and(|c| !c.is_whitespace()) {
            audio = line.trim() == "Audio";
            in_sinks = false;
            continue;
        }
        if line.contains('─') {
            in_sinks = audio && line.trim_end().ends_with("Sinks:");
            continue;
        }
        if !in_sinks {
            continue;
        }
        let entry = line.trim_start_matches(|c: char| c.is_whitespace() || c == '│');
        let (default, entry) = match entry.strip_prefix('*') {
            Some(rest) => (true, rest.trim_start()),
            None => (false, entry),
        };
        let Some((id, name)) = entry.split_once(". ") else {
            continue;
        };
        let Ok(id) = id.parse::<u32>() else { continue };
        let name = match name.rfind(" [vol:") {
            Some(i) => &name[..i],
            None => name,
        };
        let name = name.trim();
        if !name.is_empty() {
            sinks.push(Sink {
                id,
                name: name.into(),
                default,
            });
        }
    }
    sinks
}

fn words(s: &str) -> Vec<String> {
    s.to_lowercase()
        .split(|c: char| !c.is_alphanumeric())
        .filter(|w| !w.is_empty())
        .map(String::from)
        .collect()
}

const FILLER: &[&str] = &["the", "my", "a", "audio", "sound", "output"];
const BLUETOOTH_KIND: &[&str] = &[
    "headphones",
    "headphone",
    "headset",
    "earbuds",
    "earphones",
    "buds",
    "bluetooth",
];
const SCREEN_KIND: &[&str] = &["hdmi", "tv", "monitor", "displayport", "screen", "display"];
const SPEAKER_KIND: &[&str] = &["speakers", "speaker", "laptop", "built", "in", "builtin", "internal"];

fn is_screen(sink: &Sink) -> bool {
    let w = words(&sink.name);
    w.iter().any(|w| w == "hdmi" || w == "displayport")
}

/// The id of the sink `query` names: the whole name, then a unique name
/// containing every word of it; a bare kind ("headphones", "speakers",
/// "TV") picks the one sink of that kind. `bluetooth(id)` says whether a
/// sink is a Bluetooth one (asked only for kinds). Anything unclear fails
/// and lists the outputs, so the model can retry with an exact name.
pub fn pick_sink(sinks: &[Sink], query: &str, bluetooth: impl Fn(u32) -> bool) -> Result<u32, String> {
    let names = || {
        sinks
            .iter()
            .map(|s| format!("{:?}", s.name))
            .collect::<Vec<_>>()
            .join(", ")
    };
    if sinks.is_empty() {
        return Err("volume_failed: wpctl lists no audio outputs".into());
    }
    let q: Vec<String> = words(query)
        .into_iter()
        .filter(|w| !FILLER.contains(&w.as_str()))
        .collect();
    if q.is_empty() {
        return Err(format!("volume_failed: name an output: {}", names()));
    }
    let one = |found: Vec<&Sink>| -> Option<Result<u32, String>> {
        match found.as_slice() {
            [] => None,
            [s] => Some(Ok(s.id)),
            many => Some(Err(format!(
                "volume_failed: {query:?} matches several outputs: {}",
                many.iter()
                    .map(|s| format!("{:?}", s.name))
                    .collect::<Vec<_>>()
                    .join(", ")
            ))),
        }
    };
    // A kind on its own. Bluetooth first: "headphones" means the paired
    // headphones even when the laptop's jack is called "Speaker + Headphones".
    let all_in = |kind: &[&str]| q.iter().all(|w| kind.contains(&w.as_str()));
    let bt = |s: &&Sink| bluetooth(s.id);
    if all_in(BLUETOOTH_KIND) {
        if let Some(r) = one(sinks.iter().filter(bt).collect()) {
            return r;
        }
    } else if all_in(SCREEN_KIND) {
        if let Some(r) = one(sinks.iter().filter(|s| is_screen(s)).collect()) {
            return r;
        }
    } else if all_in(SPEAKER_KIND) {
        let local: Vec<&Sink> = sinks.iter().filter(|s| !is_screen(s) && !bluetooth(s.id)).collect();
        if let Some(r) = one(local) {
            return r;
        }
    }
    let exact: Vec<&Sink> = sinks.iter().filter(|s| words(&s.name) == q).collect();
    if let Some(r) = one(exact) {
        return r;
    }
    let all_words: Vec<&Sink> = sinks
        .iter()
        .filter(|s| {
            let w = words(&s.name);
            q.iter().all(|x| w.contains(x))
        })
        .collect();
    if let Some(r) = one(all_words) {
        return r;
    }
    Err(format!(
        "volume_failed: no output matches {query:?}; outputs: {}",
        names()
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(change: Volume) -> Vec<String> {
        wpctl_args(&change)
            .unwrap()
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
        assert_eq!(Wpctl::with_program(&ok).apply(&Volume::Step(-5)), Ok("wpctl"));
        assert_eq!(
            std::fs::read_to_string(&log).unwrap(),
            "set-volume -l 1.0 @DEFAULT_AUDIO_SINK@ 5%-\n"
        );
        let fail = script("fail", "echo 'Object not found' >&2; exit 1");
        let err = Wpctl::with_program(&fail).apply(&Volume::Mute(true)).unwrap_err();
        assert!(
            err.starts_with("volume_failed: wpctl exited") && err.ends_with("Object not found"),
            "{err}"
        );
        let missing = Wpctl::with_program(dir.join("missing"))
            .apply(&Volume::Set(1))
            .unwrap_err();
        assert!(missing.starts_with("volume_failed: could not run wpctl"), "{missing}");

        // A wpctl that hangs is killed: its late change never happens.
        let late = dir.join("late");
        let slow = script("slow", &format!("sleep 1; echo late > '{}'", late.display()));
        let err = Wpctl::with_program(&slow)
            .with_wait(Duration::from_millis(100))
            .apply(&Volume::Set(50))
            .unwrap_err();
        assert_eq!(err, "volume_failed: wpctl did not answer in 100 ms");
        std::thread::sleep(Duration::from_millis(1500));
        assert!(!late.exists(), "a timed-out wpctl still acted");
        let _ = std::fs::remove_dir_all(&dir);
    }

    const STATUS: &str = "\
PipeWire 'pipewire-0' [1.4.2, sergio@thinkpad, cookie:1]
 └─ Clients:
        33. WirePlumber                         [1.4.2, sergio@thinkpad, pid:1]

Audio
 ├─ Devices:
 │      50. Ryzen HD Audio Controller           [alsa]
 │      51. Rembrandt Radeon High Definition Audio Controller [alsa]
 │  
 ├─ Sinks:
 │  *   58. Ryzen HD Audio Controller Speaker + Headphones [vol: 0.40]
 │      63. Rembrandt Radeon HDMI / DisplayPort 1 Output [vol: 1.00]
 │      91. WH-1000XM4                          [vol: 0.50 MUTED]
 │  
 ├─ Sources:
 │  *   59. Ryzen HD Audio Controller Digital Microphone [vol: 1.00]
 │  
 ├─ Filters:
 │  
 └─ Streams:

Video
 ├─ Devices:
 │      70. Integrated Camera                   [v4l2]
 │  
 ├─ Sinks:
 │      99. Fake Video Sink
 │  
 └─ Sources:

Settings
 └─ Default Configured Devices:
         0. Audio/Sink    alsa_output.pci-0000_c4_00.6.analog-stereo
";

    fn sink(id: u32, name: &str, default: bool) -> Sink {
        Sink {
            id,
            name: name.into(),
            default,
        }
    }

    #[test]
    fn reads_only_the_audio_sinks_from_wpctl_status() {
        assert_eq!(
            audio_sinks(STATUS),
            vec![
                sink(58, "Ryzen HD Audio Controller Speaker + Headphones", true),
                sink(63, "Rembrandt Radeon HDMI / DisplayPort 1 Output", false),
                sink(91, "WH-1000XM4", false),
            ]
        );
        assert!(audio_sinks("").is_empty());
    }

    #[test]
    fn picks_an_output_by_name_or_kind_and_lists_the_outputs_when_unsure() {
        let sinks = audio_sinks(STATUS);
        let bt = |id| id == 91;
        let pick = |q: &str| pick_sink(&sinks, q, bt);
        assert_eq!(pick("WH-1000XM4"), Ok(91));
        assert_eq!(pick("wh 1000xm4"), Ok(91));
        // Headphones means the Bluetooth pair, not the laptop jack's name.
        assert_eq!(pick("headphones"), Ok(91));
        assert_eq!(pick("my bluetooth headphones"), Ok(91));
        assert_eq!(pick("laptop speakers"), Ok(58));
        assert_eq!(pick("the speakers"), Ok(58));
        assert_eq!(pick("TV"), Ok(63));
        assert_eq!(pick("HDMI"), Ok(63));
        assert_eq!(pick("Ryzen HD Audio Controller Speaker + Headphones"), Ok(58));
        assert_eq!(pick("radeon"), Ok(63));
        let err = pick("kitchen").unwrap_err();
        assert!(
            err.starts_with("volume_failed: no output matches \"kitchen\"") && err.contains("\"WH-1000XM4\""),
            "{err}"
        );
        assert!(pick("the").unwrap_err().starts_with("volume_failed: name an output"));
        // With no Bluetooth sink, "headphones" falls back to the names.
        assert_eq!(pick_sink(&sinks, "headphones", |_| false), Ok(58));
        // Two of a kind: refused, never a guess.
        let two = vec![sink(1, "Jabra Elite", false), sink(2, "WH-1000XM4", false)];
        let err = pick_sink(&two, "headphones", |_| true).unwrap_err();
        assert!(err.contains("matches several outputs"), "{err}");
        assert!(pick_sink(&[], "tv", bt).unwrap_err().contains("no audio outputs"));
    }

    #[cfg(unix)]
    #[test]
    fn output_sets_the_matching_sink_as_default_through_wpctl() {
        use std::os::unix::fs::PermissionsExt;
        let dir = std::env::temp_dir().join(format!("freefall-wpctl-out-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("status"), STATUS).unwrap();
        let log = dir.join("calls");
        let body = format!(
            "echo \"$@\" >> '{log}'\n\
             case \"$1\" in\n\
               status) cat '{status}' ;;\n\
               inspect) [ \"$2\" = 91 ] && echo '  * node.name = \"bluez_output.AA_BB.1\"' || echo '  * node.name = \"alsa_output.x\"' ;;\n\
             esac",
            log = log.display(),
            status = dir.join("status").display()
        );
        let prog = dir.join("wpctl");
        std::fs::write(&prog, format!("#!/bin/sh\n{body}\n")).unwrap();
        std::fs::set_permissions(&prog, std::fs::Permissions::from_mode(0o755)).unwrap();
        let w = Wpctl::with_program(&prog);
        assert_eq!(w.apply(&Volume::Output("headphones".into())), Ok("wpctl"));
        let calls = std::fs::read_to_string(&log).unwrap();
        assert_eq!(calls.lines().next(), Some("status"));
        assert_eq!(calls.lines().last(), Some("set-default 91"), "{calls}");
        std::fs::remove_file(&log).unwrap();
        // No match: nothing is changed.
        let err = w.apply(&Volume::Output("kitchen".into())).unwrap_err();
        assert!(err.contains("no output matches"), "{err}");
        let calls = std::fs::read_to_string(&log).unwrap();
        assert!(!calls.contains("set-default"), "{calls}");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
