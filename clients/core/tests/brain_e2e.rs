//! The client against the real Python brain with the scripted fake model
//! (`fake:demo`), over a loopback WebSocket. Fake OS backends: nothing on
//! this machine is captured or touched.
//!
//! Runs when FREEFALL_PYTHON points at a Python with the brain installed
//! (`make test-clients` sets it); skipped otherwise.

use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use freefall_client_core::fakes;
use freefall_client_core::privacy::{AxNode, CaptureScope, TargetBinding};
use freefall_client_core::protocol::{BrainEvent, Mode};
use freefall_client_core::safety::ConfirmPolicy;
use freefall_client_core::transport::WsTransport;
use freefall_client_core::{Client, ClientConfig};

const APP: TargetBinding = TargetBinding {
    pid: 4242,
    start_time: 1,
};

struct FakeBrain {
    child: Child,
    url: String,
}

impl Drop for FakeBrain {
    fn drop(&mut self) {
        drop(self.child.stdin.take()); // the script exits when stdin closes
        let deadline = Instant::now() + Duration::from_secs(3);
        while Instant::now() < deadline {
            if let Ok(Some(_)) = self.child.try_wait() {
                return;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn repo() -> PathBuf {
    // No canonicalize: on Windows it yields a \\?\ path some tools reject.
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..").join("..")
}

fn brain() -> Option<FakeBrain> {
    brain_hearing("search")
}

/// The fake brain, transcribing any speech as `heard`.
fn brain_hearing(heard: &str) -> Option<FakeBrain> {
    let Ok(python) = std::env::var("FREEFALL_PYTHON") else {
        eprintln!("skipped: set FREEFALL_PYTHON to a Python with the brain installed");
        return None;
    };
    let root = repo();
    let data = root.join(".scratch/fake-brain");
    std::fs::create_dir_all(&data).unwrap();
    let mut child = Command::new(python)
        .arg(root.join("clients/scripts/fake_brain.py"))
        .arg("--data-dir")
        .arg(&data)
        .arg("--stt")
        .arg(format!("fake:{heard}"))
        .current_dir(&root)
        .env_remove("OPENAI_API_KEY")
        .env_remove("ANTHROPIC_API_KEY")
        .env_remove("GEMINI_API_KEY")
        .env_remove("OPENROUTER_API_KEY")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        .spawn()
        .expect("start the fake brain");
    let mut line = String::new();
    BufReader::new(child.stdout.take().unwrap())
        .read_line(&mut line)
        .unwrap();
    let port = line
        .trim()
        .strip_prefix("PORT ")
        .unwrap_or_else(|| panic!("fake brain said {line:?}"));
    Some(FakeBrain {
        child,
        url: format!("ws://127.0.0.1:{port}/v1/session"),
    })
}

fn run_demo(c: &mut Client<WsTransport>) {
    c.capture_once().unwrap();
    c.send_text("show me a dry run").unwrap();
    let deadline = Instant::now() + Duration::from_secs(20);
    let mut last = Instant::now();
    while Instant::now() < deadline {
        if let Some(BrainEvent::TaskUpdated(t)) = c.pump(Duration::from_millis(100)).unwrap()
            && t.state == "done"
        {
            return;
        }
        if last.elapsed() > Duration::from_millis(500) {
            c.capture_once().unwrap();
            last = Instant::now();
        }
    }
    panic!("task did not finish: results {:?} log {:?}", c.results, c.log);
}

#[test]
fn dry_run_demo_with_the_real_brain_posts_nothing() {
    let Some(b) = brain() else { return };
    let (backends, h) = fakes::backends(None);
    let t = WsTransport::connect(&b.url, Duration::from_secs(5)).unwrap();
    let mut c = Client::new(ClientConfig::new("freefall-test/0.1"), t, backends);
    let created = c.start(Duration::from_secs(5)).unwrap();
    assert_eq!(created.brain, "freefall/0.2");
    run_demo(&mut c);
    let lines: Vec<&str> = c.results.iter().map(|r| r.cmd_id.as_str()).collect();
    assert!(c.results.len() >= 4, "{lines:?}");
    assert!(c.results.iter().all(|r| r.ok), "{:?}", c.results);
    let click = c.results.iter().find(|r| {
        r.observed
            .as_ref()
            .is_some_and(|o| o["planned"].to_string().contains("mouse_down"))
    });
    assert!(click.is_some(), "the demo click was planned: {:?}", c.results);
    assert!(c.said.iter().any(|s| s.contains("dry run")), "{:?}", c.said);
    assert!(h.posted.borrow().is_empty(), "dry-run posts nothing");
}

#[test]
fn runner_distinguishes_a_connection_check_from_an_unfinished_request() {
    use freefall_client_core::runner::{Args, parse_args, run};

    let Some(b) = brain() else { return };
    let mut args = parse_args(&["--fake".into(), "--brain".into(), b.url.clone()]).unwrap();
    let request = |args: &Args| run("freefall-test/0.1", args, fakes::backends(None).0);
    args.seconds = 0;
    assert!(request(&args).is_ok());
    args.text = Some("show me a dry run".into());
    assert_eq!(request(&args).unwrap_err(), "timed out before the task ended");

    // A typed click has no pointer. The brain stops this instant task before it can act.
    args.text = Some("click".into());
    args.seconds = 5;
    assert_eq!(request(&args).unwrap_err(), "task stopped");
}

#[test]
fn runner_takes_the_largest_seconds_without_overflowing() {
    // --seconds is a budget, not a deadline added to Instant::now().
    let Some(b) = brain() else { return };
    let args: Vec<String> = ["--fake", "--brain", &b.url, "--text", "show me a dry run"]
        .iter()
        .map(|s| s.to_string())
        .collect();
    let mut a = freefall_client_core::runner::parse_args(&args).unwrap();
    a.seconds = u64::MAX;
    let out = freefall_client_core::runner::run("freefall-test/0.1", &a, fakes::backends(None).0).unwrap();
    assert!(out.iter().any(|l| l.starts_with("say: ")), "{out:?}");
}

#[test]
fn the_binaries_runner_finishes_the_demo() {
    let Some(b) = brain() else { return };
    let args: Vec<String> = [
        "--fake",
        "--brain",
        &b.url,
        "--text",
        "show me a dry run",
        "--seconds",
        "20",
    ]
    .iter()
    .map(|s| s.to_string())
    .collect();
    let a = freefall_client_core::runner::parse_args(&args).unwrap();
    let out = freefall_client_core::runner::run("freefall-test/0.1", &a, fakes::backends(None).0).unwrap();
    assert!(out[0].starts_with("session s_"), "{out:?}");
    assert!(out.iter().any(|l| l.starts_with("say: ")), "{out:?}");
    // Local timings close the run (never sent to the brain).
    assert!(out.last().unwrap().starts_with("timing (median/p95): grab "), "{out:?}");
    assert!(
        !out.iter().any(|l| l.contains("ok=false") || l.contains("timed out")),
        "{out:?}"
    );
}

#[test]
fn the_runner_stops_on_escape_twice_from_the_monitor() {
    let Some(b) = brain() else { return };
    let args: Vec<String> = [
        "--fake",
        "--brain",
        &b.url,
        "--text",
        "show me a dry run",
        "--seconds",
        "20",
    ]
    .iter()
    .map(|s| s.to_string())
    .collect();
    let a = freefall_client_core::runner::parse_args(&args).unwrap();
    // The user presses Esc twice on the monitor's second poll.
    let mut polls = 0;
    let esc = |t| freefall_client_core::safety::UserEvent {
        kind: freefall_client_core::safety::UserEventKind::KeyDown { escape: true },
        tag: 0,
        t,
    };
    let hooks = freefall_client_core::runner::RunHooks {
        target: freefall_client_core::runner::FAKE_TARGET,
        user_events: Box::new(move || {
            polls += 1;
            if polls == 2 { vec![esc(1.0), esc(1.3)] } else { vec![] }
        }),
    };
    let out = freefall_client_core::runner::run_with("freefall-test/0.1", &a, fakes::backends(None).0, hooks).unwrap();
    assert!(out.iter().any(|l| l == "stopped: Esc pressed twice"), "{out:?}");
    assert!(!out.iter().any(|l| l.contains("timed out")), "{out:?}");
}

#[test]
fn private_background_demo_with_the_real_brain_stays_on_the_target() {
    let Some(b) = brain() else { return };
    let (backends, h) = fakes::backends(Some(APP));
    h.tree.borrow_mut().push(AxNode {
        role: "button".into(),
        title: Some("Search".into()),
        enabled: true,
        owner: Some(APP),
        rect: [600, 300, 80, 30],
        ..Default::default()
    });
    // The text field the demo clicks before it types.
    h.tree.borrow_mut().push(AxNode {
        role: "field".into(),
        title: Some("Message".into()),
        enabled: true,
        owner: Some(APP),
        rect: [540, 340, 200, 40],
        ..Default::default()
    });
    let mut cfg = ClientConfig::new("freefall-test/0.1");
    cfg.mode = Mode::Background;
    cfg.scope = CaptureScope::Private {
        display: 1,
        binding: APP,
        name: "FixtureApp".into(),
    };
    // This client reports no keyboard focus and cannot approve (Deny). The
    // demo clicks the text field under (640, 360) and types a phrase with
    // spaces: the click names the focus (a "field"), so nothing asks.
    assert_eq!(cfg.confirm, ConfirmPolicy::Deny);
    let t = WsTransport::connect(&b.url, Duration::from_secs(5)).unwrap();
    let mut c = Client::new(cfg, t, backends);
    c.start(Duration::from_secs(5)).unwrap();
    run_demo(&mut c);
    assert!(!c.log.iter().any(|l| l.starts_with("confirm ")), "{:?}", c.log);
    assert!(c.results.iter().all(|r| r.ok), "{:?}", c.results);
    let posted = h.posted.borrow();
    assert!(!posted.is_empty(), "background input went to the fake target");
    assert!(posted.iter().all(|(m, _)| *m == Mode::Background));
    assert!(h.ax_reads.borrow().iter().all(|r| *r == APP));
    assert!(!c.log.iter().any(|l| l.starts_with("brain error")), "{:?}", c.log);
}

#[test]
fn a_spoken_request_from_a_wav_runs_like_a_typed_one() {
    // The fake brain transcribes any speech as "search" (stt fake:search).
    let Some(b) = brain() else { return };
    let dir = repo().join(".scratch/wav-e2e");
    std::fs::create_dir_all(&dir).unwrap();
    let path = dir.join("speech.wav");
    let wav = tone_wav();
    std::fs::write(&path, &wav).unwrap();
    let args: Vec<String> = [
        "--fake",
        "--brain",
        &b.url,
        "--wav",
        path.to_str().unwrap(),
        "--seconds",
        "20",
    ]
    .iter()
    .map(|s| s.to_string())
    .collect();
    let mut a = freefall_client_core::runner::parse_args(&args).unwrap();
    // The fake brain's speech-to-text does not count as local: refused
    // unless asked for, before any audio is sent.
    let refused = freefall_client_core::runner::run("freefall-test/0.1", &a, fakes::backends(None).0);
    a.cloud_speech = true;
    let out = freefall_client_core::runner::run("freefall-test/0.1", &a, fakes::backends(None).0);
    // Silence starts nothing, and the reason comes back at once.
    let mut silent: Vec<u8> = [&wav[..40], &32_000u32.to_le_bytes()[..], &[0u8; 32_000][..]].concat();
    silent[4..8].copy_from_slice(&(36u32 + 32_000).to_le_bytes());
    std::fs::write(&path, silent).unwrap();
    let started = Instant::now();
    let quiet = freefall_client_core::runner::run("freefall-test/0.1", &a, fakes::backends(None).0);
    std::fs::remove_file(&path).unwrap(); // never keep audio
    assert!(refused.unwrap_err().contains("--cloud-speech"));
    let out = out.unwrap();
    assert!(
        out.iter()
            .any(|l| l.starts_with("voice: this recording may be sent to")),
        "{out:?}"
    );
    assert!(out.iter().any(|l| l.starts_with("say: ")), "{out:?}");
    assert!(out.iter().any(|l| l.starts_with("heard: ")), "{out:?}");
    assert!(!out.iter().any(|l| l.contains("ok=false")), "{out:?}");
    assert_eq!(quiet.unwrap_err(), "speech: No speech heard");
    assert!(started.elapsed() < Duration::from_secs(10), "not the 20 s budget");
}

/// One second of a loud 220 Hz tone, 16 kHz stereo: well above silence.
fn tone_wav() -> Vec<u8> {
    let samples: Vec<i16> = (0..16_000)
        .flat_map(|i| {
            let v = ((i as f64 * 220.0 * std::f64::consts::TAU / 16_000.0).sin() * 8_000.0) as i16;
            [v, v]
        })
        .collect();
    let data: Vec<u8> = samples.iter().flat_map(|s| s.to_le_bytes()).collect();
    let mut wav = Vec::new();
    wav.extend_from_slice(b"RIFF");
    wav.extend_from_slice(&(36 + data.len() as u32).to_le_bytes());
    wav.extend_from_slice(b"WAVEfmt ");
    for v in [
        16u32.to_le_bytes().to_vec(),
        1u16.to_le_bytes().to_vec(),
        2u16.to_le_bytes().to_vec(),
    ] {
        wav.extend_from_slice(&v);
    }
    wav.extend_from_slice(&16_000u32.to_le_bytes());
    wav.extend_from_slice(&64_000u32.to_le_bytes());
    wav.extend_from_slice(&4u16.to_le_bytes());
    wav.extend_from_slice(&16u16.to_le_bytes());
    wav.extend_from_slice(b"data");
    wav.extend_from_slice(&(data.len() as u32).to_le_bytes());
    wav.extend_from_slice(&data);
    wav
}

#[test]
fn a_spoken_stop_ends_the_run_at_once() {
    // "stop" said instead of a request: the brain pauses and starts nothing.
    let Some(b) = brain_hearing("stop") else { return };
    let dir = repo().join(".scratch/wav-stop-e2e");
    std::fs::create_dir_all(&dir).unwrap();
    let path = dir.join("stop.wav");
    std::fs::write(&path, tone_wav()).unwrap();
    let args: Vec<String> = [
        "--fake",
        "--brain",
        &b.url,
        "--wav",
        path.to_str().unwrap(),
        "--cloud-speech",
    ]
    .iter()
    .map(|s| s.to_string())
    .collect();
    let a = freefall_client_core::runner::parse_args(&args).unwrap();
    let started = Instant::now();
    let out = freefall_client_core::runner::run("freefall-test/0.1", &a, fakes::backends(None).0);
    std::fs::remove_file(&path).unwrap(); // never keep audio
    let out = out.unwrap();
    assert!(
        out.iter()
            .any(|l| l == "stopped: the brain paused before starting a task (a spoken or other stop)"),
        "{out:?}"
    );
    assert!(started.elapsed() < Duration::from_secs(10), "not the 30 s budget");
}
