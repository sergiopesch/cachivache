//! `volume` lines: the default audio output through PipeWire's `wpctl`
//! (WirePlumber). Plain std, so it also builds in the Windows cross-check.
//!
//! The level is capped at 100% (`-l 1.0`): a step never pushes past it.
//! `volume output "Name"` makes another output the default: the name is
//! matched against the sinks `wpctl status` lists (the names GNOME's sound
//! settings show), or a kind ("headphones", "speakers", "TV").

use std::ffi::OsString;
use std::path::PathBuf;
use std::time::Duration;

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

    /// A level or mute change. `Output` goes through [`OutputSwitch`].
    pub fn apply(&self, change: &Volume) -> Result<&'static str, String> {
        match wpctl_args(change) {
            Some(args) => self.run(&args).map(|_| "wpctl"),
            None => Err("bad_command: volume output runs as a background switch".into()),
        }
    }

    /// The default output's level now (`wpctl get-volume`), or None.
    pub fn level(&self) -> Option<freefall_client_core::backend::VolumeLevel> {
        let out = self.run(&["get-volume".into(), SINK.into()]).ok()?;
        parse_level(&out)
    }

    /// Run `wpctl args`, returning what it printed (see [`crate::tool::run`]).
    fn run(&self, args: &[OsString]) -> Result<String, String> {
        crate::tool::run(&self.program, "wpctl", args, &[], self.wait, "volume_failed")
    }
}

/// `Volume: 0.45` or `Volume: 0.45 [MUTED]` (wpctl get-volume) as a level.
pub fn parse_level(out: &str) -> Option<freefall_client_core::backend::VolumeLevel> {
    let rest = out.trim().strip_prefix("Volume:")?.trim();
    let mut parts = rest.split_whitespace();
    let value: f64 = parts.next()?.parse().ok()?;
    if !value.is_finite() || !(0.0..=1.5).contains(&value) {
        return None;
    }
    let muted = parts.any(|p| p == "[MUTED]");
    Some(freefall_client_core::backend::VolumeLevel {
        percent: (value * 100.0).round() as u16,
        muted,
    })
}

/// Where a `volume output` switch is. Behind a mutex shared with the worker.
enum Switch {
    /// Reading `wpctl status` / `inspect`: nothing changed yet.
    Finding,
    /// `wpctl set-default` is running.
    Applying,
    /// The outcome, and the output to return to after a switch that
    /// happened: kept until the session takes the result, so a Stop read
    /// first still switches back.
    Done(Result<&'static str, String>, Option<Switched>),
    Taken,
    /// The user stopped: the worker switches nothing, or switches back.
    Stopped,
}

/// A switch that happened: the output to return to (Stop) and both names,
/// which the brain shows and uses for Undo (`volume output "<from>"`).
#[derive(Debug, Clone)]
struct Switched {
    previous: u32,
    from: String,
    to: String,
}

/// A `volume output` switch on a worker thread, so the session keeps
/// reading the stop shortcut while `wpctl` lists and inspects the sinks.
/// Cancelled before `set-default`, nothing changes; cancelled while or
/// after it ran, the previous default output is restored.
pub struct OutputSwitch {
    state: std::sync::Arc<std::sync::Mutex<Switch>>,
    finished: crate::tool::Finished,
    /// Switches back when Stop arrives after the switch finished.
    wpctl: Wpctl,
    /// The names of a switch the session took as done.
    switched: Option<(String, String)>,
}

impl OutputSwitch {
    pub fn start(wpctl: Wpctl, device: &str) -> Self {
        OutputSwitch::start_matching(wpctl, device, false)
    }

    /// `start`; `exact`: `device` is the full name of one output (a card's
    /// Undo), never matched by kind or words.
    pub fn start_matching(wpctl: Wpctl, device: &str, exact: bool) -> Self {
        let undo = wpctl.clone();
        let state = std::sync::Arc::new(std::sync::Mutex::new(Switch::Finding));
        let shared = state.clone();
        let device = device.to_string();
        let finished = crate::tool::Finished::default();
        let guard = finished.guard();
        std::thread::spawn(move || {
            let _guard = guard;
            let lock = || shared.lock().unwrap_or_else(|e| e.into_inner());
            let found = wpctl.run(&["status".into()]).and_then(|status| {
                let sinks = audio_sinks(&status);
                let previous = sinks.iter().find(|s| s.default).map(|s| s.id);
                let id = if exact {
                    pick_sink_exact(&sinks, &device)
                } else {
                    pick_sink(&sinks, &device, |id| {
                        // Only kinds need this: is the sink a Bluetooth one?
                        let out = wpctl.run(&["inspect".into(), id.to_string().into()])?;
                        is_bluetooth_node(&out)
                            .ok_or_else(|| format!("volume_failed: wpctl inspect {id} shows no node.name"))
                    })
                }?;
                // Stop must be able to undo the switch: with no current
                // default to return to, fail before changing anything.
                let previous = previous
                    .ok_or_else(|| "volume_failed: wpctl shows no current default output to return to".to_string())?;
                let name = |id: u32| {
                    sinks
                        .iter()
                        .find(|s| s.id == id)
                        .map(|s| s.name.clone())
                        .unwrap_or_default()
                };
                Ok((id, previous, name(previous), name(id)))
            });
            let (id, previous, from, to) = {
                let mut st = lock();
                if matches!(*st, Switch::Stopped) {
                    return;
                }
                match found {
                    Ok((id, previous, ..)) if id == previous => {
                        // Already the default: nothing to change.
                        *st = Switch::Done(Ok("wpctl"), None);
                        return;
                    }
                    Ok(v) => {
                        *st = Switch::Applying;
                        v
                    }
                    Err(e) => {
                        *st = Switch::Done(Err(e), None);
                        return;
                    }
                }
            };
            let result = wpctl.run(&["set-default".into(), id.to_string().into()]);
            let mut st = lock();
            if matches!(*st, Switch::Stopped) {
                drop(st);
                if result.is_ok() {
                    let _ = wpctl.run(&["set-default".into(), previous.to_string().into()]);
                }
                return;
            }
            *st = match result {
                Ok(_) => Switch::Done(Ok("wpctl"), Some(Switched { previous, from, to })),
                Err(e) => Switch::Done(Err(e), None),
            };
        });
        OutputSwitch {
            state,
            finished,
            wpctl: undo,
            switched: None,
        }
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, Switch> {
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }
}

impl freefall_client_core::backend::Pending for OutputSwitch {
    fn poll(&mut self) -> Option<Result<&'static str, String>> {
        let taken = {
            let mut st = self.lock();
            match std::mem::replace(&mut *st, Switch::Taken) {
                Switch::Done(r, switched) => Some((r, switched)),
                other => {
                    *st = other;
                    None
                }
            }
        };
        let (r, switched) = taken?;
        self.switched = switched.map(|s| (s.from, s.to));
        Some(r)
    }

    fn observed(&self) -> Option<serde_json::Value> {
        let (from, to) = self.switched.as_ref()?;
        (!from.is_empty() && !to.is_empty()).then(|| serde_json::json!({ "from": from, "to": to }))
    }

    fn cancel(&mut self) -> Option<String> {
        let (stopped, previous) = {
            let mut st = self.lock();
            match std::mem::replace(&mut *st, Switch::Stopped) {
                Switch::Finding | Switch::Applying => (true, None),
                // Switched, but the session never took the result.
                Switch::Done(_, switched) => (false, switched.map(|s| s.previous)),
                other => {
                    *st = other;
                    (false, None)
                }
            }
        };
        if let Some(previous) = previous {
            let _ = self.wpctl.run(&["set-default".into(), previous.to_string().into()]);
        }
        if stopped {
            // Do not return (and let the client exit) before the switch
            // back has run. Every wpctl call is capped at 2 s.
            self.finished.wait(Duration::from_secs(5));
        }
        None
    }
}

impl Drop for OutputSwitch {
    fn drop(&mut self) {
        freefall_client_core::backend::Pending::cancel(self);
    }
}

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

/// From `wpctl inspect`: whether the node is a BlueZ output, or `None`
/// when it shows no `node.name` (unknown is never "not Bluetooth").
pub fn is_bluetooth_node(inspect: &str) -> Option<bool> {
    inspect.lines().find_map(|l| {
        let (key, value) = l.trim_start_matches([' ', '*']).split_once('=')?;
        (key.trim() == "node.name").then(|| value.trim().trim_matches('"').starts_with("bluez_output"))
    })
}

/// The id of the sink `query` names: the whole name, then a unique name
/// containing every word of it; a bare kind ("headphones", "speakers",
/// "TV") picks the one sink of that kind. `bluetooth(id)` says whether a
/// sink is a Bluetooth one (asked only for kinds); if it cannot tell for
/// any sink, the kind fails rather than guess. Anything unclear fails and
/// lists the outputs, so the model can retry with an exact name.
/// The one output named exactly `name`: no kind, word or case fallback.
pub fn pick_sink_exact(sinks: &[Sink], name: &str) -> Result<u32, String> {
    let found: Vec<&Sink> = sinks.iter().filter(|s| s.name == name).collect();
    match found.as_slice() {
        [s] => Ok(s.id),
        [] => Err(format!("volume_failed: no output is named exactly {name:?}")),
        many => Err(format!("volume_failed: {} outputs are named {name:?}", many.len())),
    }
}

pub fn pick_sink(sinks: &[Sink], query: &str, bluetooth: impl Fn(u32) -> Result<bool, String>) -> Result<u32, String> {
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
    // The whole name first, filler words and all ("USB Audio" over "USB").
    let full = words(query);
    if let Some(r) = one(sinks.iter().filter(|s| words(&s.name) == full).collect()) {
        return r;
    }
    let q: Vec<String> = full.into_iter().filter(|w| !FILLER.contains(&w.as_str())).collect();
    if q.is_empty() {
        return Err(format!("volume_failed: name an output: {}", names()));
    }
    // A kind on its own. Bluetooth first: "headphones" means the paired
    // headphones even when the laptop's jack is called "Speaker + Headphones".
    let all_in = |kind: &[&str]| q.iter().all(|w| kind.contains(&w.as_str()));
    // Every sink classified, or the kind fails: a sink that could not be
    // inspected might be the headphones, so never fall back to a name.
    let classify =
        || -> Result<Vec<(&Sink, bool)>, String> { sinks.iter().map(|s| Ok((s, bluetooth(s.id)?))).collect() };
    if all_in(BLUETOOTH_KIND) {
        let found = classify()?.into_iter().filter(|(_, bt)| *bt).map(|(s, _)| s).collect();
        if let Some(r) = one(found) {
            return r;
        }
    } else if all_in(SCREEN_KIND) {
        if let Some(r) = one(sinks.iter().filter(|s| is_screen(s)).collect()) {
            return r;
        }
    } else if all_in(SPEAKER_KIND) {
        let local: Vec<&Sink> = classify()?
            .into_iter()
            .filter(|(s, bt)| !bt && !is_screen(s))
            .map(|(s, _)| s)
            .collect();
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
    #[test]
    fn reads_the_level_wpctl_prints() {
        use freefall_client_core::backend::VolumeLevel;
        assert_eq!(
            super::parse_level("Volume: 0.45\n"),
            Some(VolumeLevel {
                percent: 45,
                muted: false
            })
        );
        assert_eq!(
            super::parse_level("Volume: 0.30 [MUTED]"),
            Some(VolumeLevel {
                percent: 30,
                muted: true
            })
        );
        assert_eq!(
            super::parse_level("Volume: 1.20"),
            Some(VolumeLevel {
                percent: 120,
                muted: false
            })
        );
        for bad in ["", "Volume:", "Volume: x", "Volume: NaN", "Volume: 9.0", "Mute: 0.4"] {
            assert_eq!(super::parse_level(bad), None, "{bad}");
        }
    }

    use super::*;
    #[cfg(unix)]
    use std::time::Instant;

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
        let bt = |id| Ok(id == 91);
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
        assert_eq!(pick_sink(&sinks, "headphones", |_| Ok(false)), Ok(58));
        // Two of a kind: refused, never a guess.
        let two = vec![sink(1, "Jabra Elite", false), sink(2, "WH-1000XM4", false)];
        let err = pick_sink(&two, "headphones", |_| Ok(true)).unwrap_err();
        assert!(err.contains("matches several outputs"), "{err}");
        assert!(pick_sink(&[], "tv", bt).unwrap_err().contains("no audio outputs"));
        // A whole name wins over a shorter one, filler words and all.
        let usb = vec![sink(1, "USB", false), sink(2, "USB Audio", false)];
        assert_eq!(pick_sink(&usb, "USB Audio", |_| Ok(false)), Ok(2));
        assert_eq!(pick_sink(&usb, "the USB", |_| Ok(false)), Ok(1));
        let studio = vec![sink(1, "Studio", false), sink(2, "Studio Audio", false)];
        assert_eq!(pick_sink(&studio, "Studio Audio", |_| Ok(false)), Ok(2));
        // A sink that cannot be classified fails a kind: never the jack.
        let unsure = |id| {
            if id == 91 {
                Err("volume_failed: inspect 91".to_string())
            } else {
                Ok(false)
            }
        };
        assert_eq!(
            pick_sink(&sinks, "headphones", unsure),
            Err("volume_failed: inspect 91".into())
        );
        assert_eq!(
            pick_sink(&sinks, "speakers", unsure),
            Err("volume_failed: inspect 91".into())
        );
        // Names need no inspection.
        assert_eq!(pick_sink(&sinks, "WH-1000XM4", unsure), Ok(91));
        assert_eq!(is_bluetooth_node("  * node.name = \"bluez_output.AA.1\"\n"), Some(true));
        assert_eq!(is_bluetooth_node("    node.name = \"alsa_output.x\"\n"), Some(false));
        assert_eq!(is_bluetooth_node("  * node.description = \"x\"\n"), None);
    }

    /// A fake wpctl that logs its calls, prints `STATUS`, says sink 91 is
    /// Bluetooth, and sleeps `status_s` / `set_s` seconds in those calls.
    #[cfg(unix)]
    fn fake_wpctl(tag: &str, status_s: &str, set_s: &str) -> (std::path::PathBuf, std::path::PathBuf) {
        use std::os::unix::fs::PermissionsExt;
        let dir = std::env::temp_dir().join(format!("freefall-wpctl-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("status"), STATUS).unwrap();
        let log = dir.join("calls");
        let body = format!(
            "echo \"$@\" >> '{log}'\n\
             case \"$1\" in\n\
               status) sleep {status_s}; cat '{status}' ;;\n\
               inspect) {inspect} ;;\n\
               set-default) sleep {set_s} ;;\n\
             esac",
            log = log.display(),
            status = dir.join("status").display(),
            inspect = if tag.contains("badinspect") {
                // 58 is the jack; inspecting 91 fails.
                "[ \"$2\" = 91 ] && exit 1 || echo '  * node.name = \"alsa_output.x\"'"
            } else {
                "[ \"$2\" = 91 ] && echo '  * node.name = \"bluez_output.AA_BB.1\"' || echo '  * node.name = \"alsa_output.x\"'"
            }
        );
        let prog = dir.join("wpctl");
        std::fs::write(&prog, format!("#!/bin/sh\n{body}\n")).unwrap();
        std::fs::set_permissions(&prog, std::fs::Permissions::from_mode(0o755)).unwrap();
        (prog, log)
    }

    #[cfg(unix)]
    fn wait_done(mut sw: OutputSwitch) -> Result<&'static str, String> {
        use freefall_client_core::backend::Pending;
        let start = Instant::now();
        loop {
            if let Some(r) = sw.poll() {
                return r;
            }
            assert!(start.elapsed() < Duration::from_secs(10), "switch never finished");
            std::thread::sleep(Duration::from_millis(5));
        }
    }

    #[cfg(unix)]
    fn calls(log: &std::path::Path) -> String {
        std::fs::read_to_string(log).unwrap_or_default()
    }

    #[cfg(unix)]
    #[test]
    fn output_sets_the_matching_sink_as_default_through_wpctl() {
        let (prog, log) = fake_wpctl("out", "0", "0");
        let w = Wpctl::with_program(&prog);
        assert_eq!(wait_done(OutputSwitch::start(w.clone(), "headphones")), Ok("wpctl"));
        let c = calls(&log);
        assert_eq!(c.lines().next(), Some("status"));
        assert_eq!(c.lines().last(), Some("set-default 91"), "{c}");
        std::fs::remove_file(&log).unwrap();
        // No match: nothing is changed.
        let err = wait_done(OutputSwitch::start(w.clone(), "kitchen")).unwrap_err();
        assert!(err.contains("no output matches"), "{err}");
        assert!(!calls(&log).contains("set-default"), "{}", calls(&log));
        assert!(
            w.apply(&Volume::Output("tv".into())).is_err(),
            "only the switch sets outputs"
        );
        // No current default: nothing to restore on Stop, so no switch.
        std::fs::write(
            prog.parent().unwrap().join("status"),
            STATUS.replace(" *   58.", "     58."),
        )
        .unwrap();
        std::fs::remove_file(&log).unwrap();
        let err = wait_done(OutputSwitch::start(w.clone(), "headphones")).unwrap_err();
        assert!(err.contains("no current default output"), "{err}");
        assert!(!calls(&log).contains("set-default"), "{}", calls(&log));
        // Already the default: done with no set-default call.
        std::fs::write(prog.parent().unwrap().join("status"), STATUS).unwrap();
        std::fs::remove_file(&log).unwrap();
        assert_eq!(wait_done(OutputSwitch::start(w.clone(), "speakers")), Ok("wpctl"));
        assert!(!calls(&log).contains("set-default"), "{}", calls(&log));
        // An inspection that fails never lets "headphones" reach the jack.
        let (bad, bad_log) = fake_wpctl("badinspect", "0", "0");
        let err = wait_done(OutputSwitch::start(Wpctl::with_program(&bad), "headphones")).unwrap_err();
        assert!(err.starts_with("volume_failed: wpctl exited"), "{err}");
        assert!(!calls(&bad_log).contains("set-default"), "{}", calls(&bad_log));
        let _ = std::fs::remove_dir_all(bad.parent().unwrap());
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[test]
    fn an_exact_output_pick_never_falls_back_to_a_similar_name() {
        let sink = |id, name: &str| Sink {
            id,
            name: name.into(),
            default: false,
        };
        let sinks = vec![sink(1, "Studio Pro"), sink(2, "Speakers")];
        // "Studio" went away: the fuzzy pick takes Studio Pro, the exact one refuses.
        assert_eq!(pick_sink(&sinks, "Studio", |_| Ok(false)), Ok(1));
        assert!(
            pick_sink_exact(&sinks, "Studio")
                .unwrap_err()
                .contains("no output is named exactly")
        );
        assert!(pick_sink_exact(&sinks, "studio pro").is_err(), "case counts");
        assert_eq!(pick_sink_exact(&sinks, "Studio Pro"), Ok(1));
        let twins = vec![sink(1, "USB"), sink(2, "USB")];
        assert!(pick_sink_exact(&twins, "USB").is_err());
    }

    #[cfg(unix)]
    #[test]
    fn a_switch_reports_both_output_names_for_undo_and_no_switch_reports_none() {
        use freefall_client_core::backend::Pending;
        let (prog, _log) = fake_wpctl("names", "0", "0");
        let w = Wpctl::with_program(&prog);
        let mut sw = OutputSwitch::start(w.clone(), "headphones");
        let start = Instant::now();
        while sw.poll().is_none() {
            assert!(start.elapsed() < Duration::from_secs(10));
            std::thread::sleep(Duration::from_millis(5));
        }
        assert_eq!(
            sw.observed(),
            Some(serde_json::json!({
                "from": "Ryzen HD Audio Controller Speaker + Headphones",
                "to": "WH-1000XM4"
            }))
        );
        // Already the default: nothing changed, nothing to undo.
        let mut same = OutputSwitch::start(w, "speakers");
        while same.poll().is_none() {
            std::thread::sleep(Duration::from_millis(5));
        }
        assert_eq!(same.observed(), None);
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn a_stop_while_finding_the_output_switches_nothing() {
        use freefall_client_core::backend::Pending;
        let (prog, log) = fake_wpctl("stop-find", "0.3", "0");
        let mut sw = OutputSwitch::start(Wpctl::with_program(&prog), "headphones");
        std::thread::sleep(Duration::from_millis(50));
        sw.cancel();
        std::thread::sleep(Duration::from_millis(800));
        assert_eq!(sw.poll(), None, "a stopped switch reports nothing");
        assert!(!calls(&log).contains("set-default"), "{}", calls(&log));
        // Dropped without a poll or cancel: the same.
        std::fs::remove_file(&log).unwrap();
        drop(OutputSwitch::start(Wpctl::with_program(&prog), "headphones"));
        std::thread::sleep(Duration::from_millis(800));
        assert!(!calls(&log).contains("set-default"), "{}", calls(&log));
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn a_stop_while_switching_restores_the_previous_output() {
        use freefall_client_core::backend::Pending;
        let (prog, log) = fake_wpctl("stop-apply", "0", "0.3");
        let mut sw = OutputSwitch::start(Wpctl::with_program(&prog), "headphones");
        let start = Instant::now();
        while !calls(&log).contains("set-default 91") {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(5));
        }
        sw.cancel();
        // cancel returns only after the switch back ran (the client may exit next).
        let c = calls(&log);
        assert_eq!(c.lines().last(), Some("set-default 58"), "back to the old default: {c}");
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn a_stop_after_the_switch_finished_but_before_it_was_taken_switches_back() {
        use freefall_client_core::backend::Pending;
        let (prog, log) = fake_wpctl("late", "0", "0");
        let mut sw = OutputSwitch::start(Wpctl::with_program(&prog), "headphones");
        let start = Instant::now();
        while !matches!(*sw.lock(), Switch::Done(..)) {
            assert!(start.elapsed() < Duration::from_secs(5), "never finished");
            std::thread::sleep(Duration::from_millis(5));
        }
        sw.cancel();
        assert_eq!(sw.poll(), None, "a cancelled result is never reported");
        let c = calls(&log);
        assert_eq!(c.lines().last(), Some("set-default 58"), "back to the old default: {c}");
        // Taken first, the result stands.
        let _ = std::fs::remove_file(&log);
        let mut sw = OutputSwitch::start(Wpctl::with_program(&prog), "headphones");
        let start = Instant::now();
        let r = loop {
            if let Some(r) = sw.poll() {
                break r;
            }
            assert!(start.elapsed() < Duration::from_secs(5), "never finished");
            std::thread::sleep(Duration::from_millis(5));
        };
        sw.cancel();
        assert_eq!(r, Ok("wpctl"));
        assert_eq!(calls(&log).lines().last(), Some("set-default 91"));
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }
}
