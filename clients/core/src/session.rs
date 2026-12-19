//! One client session with the brain: send frames and element tables, run the
//! brain's commands through the mode gate, answer confirmations and queries.
//!
//! Defaults are the safe ones: dry-run mode (plan, post nothing), full-screen
//! capture unless the user picks Private mode, confirmations denied by a
//! client without UI, Esc twice stops everything.

use std::collections::VecDeque;
use std::time::{Duration, Instant};

use serde::Serialize;
use serde_json::{Value, json};

use crate::backend::{Acquired, AxAction, Backends, Launcher, NoLauncher, OpenScope};
use crate::lines::{self, Line, Volume};
use crate::media::{self, MediaKind};
use crate::plan::{self, Mapping};
use crate::privacy::{self, CaptureScope, FrameGuard, TargetBinding};
use crate::protocol::*;
use crate::safety::{self, ConfirmPolicy, Decision, InputArbiter, UserEvent};
use crate::timing::{self, Timings};
use crate::transport::{Incoming, Transport};

/// Brain event reads kept to stamp buffered frames (a few seconds' worth).
const BRAIN_READS_KEPT: usize = 256;

#[derive(Debug, Clone)]
pub struct ClientConfig {
    /// `client` in session.create, e.g. "freefall-windows/0.1".
    pub client_name: String,
    pub mode: Mode,
    pub scope: CaptureScope,
    pub drive_consent: bool,
    pub confirm: ConfirmPolicy,
    /// `platform` in session.create (macos, windows, linux): the brain plans
    /// ctrl shortcuts on Windows and Linux. From the client name by default.
    pub platform: Option<String>,
    /// `standby` in session.create: no capture, no requests, and only
    /// system lines run (see [`crate::protocol::SessionCreate::standby`]).
    pub standby: bool,
    /// The request was heard hands-free (always-on listening): sent as the
    /// `speech.hands_free` capability.
    pub hands_free: bool,
    /// A hands-free peek only: the listening client is full screen and not
    /// in Guide, so the brain may start lookups on the words so far (sent
    /// as `lookups.ahead`). Never set on a session that carries a request.
    pub look_ahead: bool,
    /// A hands-free peek only: the brain may say that its words are one
    /// complete instant command (sent as `speech.close_early`).
    pub close_early: bool,
}

impl ClientConfig {
    pub fn new(client_name: &str) -> Self {
        ClientConfig {
            client_name: client_name.to_string(),
            mode: Mode::DryRun,
            scope: CaptureScope::FullScreen { display: 1 },
            drive_consent: false,
            confirm: ConfirmPolicy::Deny,
            platform: platform_of(client_name).map(str::to_string),
            standby: false,
            hands_free: false,
            look_ahead: false,
            close_early: false,
        }
    }
}

/// Drains the user's input since the last call (the OS monitor).
pub type UserMonitor = Box<dyn FnMut() -> Vec<UserEvent>>;

const KEEP_FRAMES: usize = 16;
const KEEP_TABLES: usize = 8;

pub struct Client<T: Transport> {
    pub cfg: ClientConfig,
    t: T,
    b: Backends,
    /// Opens apps and folders by name; kept out of [`Backends`] so clients
    /// without one ([`NoLauncher`]) need no change.
    launcher: Box<dyn Launcher>,
    started: Instant,
    ids: u64,
    pub session: Option<String>,
    seq: u32,
    /// Newest brain event `ts` received (`capture.after_ts`); -1 before any.
    brain_ts: f64,
    /// When each newer brain `ts` was read, to stamp a frame by when its
    /// pixels were acquired (a buffered stream frame can predate the grab).
    brain_reads: VecDeque<(Instant, f64)>,
    audio_seq: u32,
    frames: VecDeque<(u32, Mapping)>,
    guard: FrameGuard,
    tables: VecDeque<(String, Vec<AxElement>)>,
    last_table: Option<(Vec<AxElement>, [u32; 2])>,
    table_serial: u32,
    arbiter: InputArbiter,
    in_flight: Vec<String>,
    stopped: bool,
    /// A takeover NACKed the batch while a pending action ran (`finish`
    /// consumed it): the rest of the batch must not run either.
    taken_over: bool,
    /// The OS user-input monitor (low-level hooks on Windows), polled between
    /// brain messages and before every command, so takeover and Esc twice
    /// fire while a batch runs.
    monitor: Option<UserMonitor>,
    /// Local-only notes (never sent to the brain or a model).
    pub log: Vec<String>,
    pub said: Vec<String>,
    pub labels: Vec<String>,
    pub results: Vec<CommandResult>,
    /// Local-only timings (never sent); see `timing`.
    pub timings: Timings,
}

impl<T: Transport> Client<T> {
    pub fn new(cfg: ClientConfig, t: T, b: Backends) -> Self {
        let guard = FrameGuard::new(&cfg.scope);
        Client {
            cfg,
            t,
            b,
            launcher: Box::new(NoLauncher),
            started: Instant::now(),
            ids: 0,
            session: None,
            seq: 0,
            brain_ts: -1.0,
            brain_reads: VecDeque::new(),
            audio_seq: 0,
            frames: VecDeque::new(),
            guard,
            tables: VecDeque::new(),
            last_table: None,
            table_serial: 0,
            arbiter: InputArbiter::new(),
            in_flight: Vec::new(),
            stopped: false,
            taken_over: false,
            monitor: None,
            log: Vec::new(),
            said: Vec::new(),
            labels: Vec::new(),
            results: Vec::new(),
            timings: Timings::default(),
        }
    }

    /// `capture.after_ts`: the newest brain `ts` read strictly before `at`.
    fn brain_ts_before(&self, at: Instant) -> Option<f64> {
        // Older than every kept read: claim nothing.
        self.brain_reads
            .iter()
            .rev()
            .find(|(read, _)| *read < at)
            .map(|(_, ts)| *ts)
    }

    pub fn now(&self) -> f64 {
        self.started.elapsed().as_secs_f64()
    }

    pub fn stopped(&self) -> bool {
        self.stopped
    }

    fn send(&mut self, kind: &str, data: &impl Serialize) -> Result<(), String> {
        self.ids += 1;
        let text = encode(kind, self.session.as_deref(), self.now(), self.ids, data);
        self.t.send_text(text)
    }

    fn binding(&self) -> Option<TargetBinding> {
        self.cfg.scope.binding()
    }

    /// Send `session.create` and wait for `session.created`.
    pub fn start(&mut self, timeout: Duration) -> Result<SessionCreated, String> {
        let mut modes = vec![Mode::DryRun];
        if self.cfg.mode != Mode::DryRun {
            modes.push(self.cfg.mode);
        }
        let target_app = match &self.cfg.scope {
            CaptureScope::Private { name, .. } => Some(name.clone()),
            CaptureScope::FullScreen { .. } => None,
        };
        let mut capabilities = vec![
            CAPABILITIES[0].to_string(),
            CAPABILITIES[4].to_string(),
            CAPABILITIES[7].to_string(),  // frames carry after_brain_ts
            CAPABILITIES[11].to_string(), // waits for queued tasks
            CAPABILITIES[16].to_string(), // says where the decision step sends speech
        ];
        if target_app.is_some() {
            capabilities.push(CAPABILITIES[1].to_string()); // element tables need a bound target
        }
        if self.cfg.platform.as_deref() == Some("linux") && self.launcher.supports_app_only() {
            capabilities.push(CAPABILITIES[2].to_string());
            if target_app.is_none() && self.launcher.supports_desktop_id() {
                capabilities.push(CAPABILITIES[3].to_string());
            }
            if target_app.is_none() && self.launcher.supports_brave_snap() {
                capabilities.push(CAPABILITIES[6].to_string());
            }
        }
        if self.cfg.platform.as_deref() == Some("linux") && self.launcher.supports_exact_devices() {
            capabilities.push(CAPABILITIES[8].to_string());
        }
        // Music is a whole-computer action: full-screen sessions only.
        if self.cfg.platform.as_deref() == Some("linux") && target_app.is_none() && self.launcher.supports_media() {
            capabilities.push(CAPABILITIES[5].to_string());
            capabilities.push(CAPABILITIES[9].to_string()); // media now
        }
        // A web address goes to the whole desktop's browser: never in a
        // session bound to one app.
        if self.cfg.platform.as_deref() == Some("linux") && target_app.is_none() && self.launcher.supports_url() {
            capabilities.push(CAPABILITIES[14].to_string());
            if self.launcher.supports_url_brave() {
                capabilities.push(CAPABILITIES[15].to_string());
            }
        }
        // Quitting an app acts on the whole desktop: never in a session
        // bound to one app.
        if self.cfg.platform.as_deref() == Some("linux") && target_app.is_none() && self.launcher.supports_quit() {
            capabilities.push(CAPABILITIES[17].to_string());
        }
        // So does minimising one.
        if self.cfg.platform.as_deref() == Some("linux") && target_app.is_none() && self.launcher.supports_minimise() {
            capabilities.push(CAPABILITIES[19].to_string());
        }
        // A web address in a named browser acts on the whole desktop too.
        if self.cfg.platform.as_deref() == Some("linux") && target_app.is_none() && self.launcher.supports_url_in_app()
        {
            capabilities.push(CAPABILITIES[18].to_string());
        }
        if self.cfg.hands_free {
            capabilities.push(CAPABILITIES[10].to_string());
        }
        if self.cfg.look_ahead {
            capabilities.push(CAPABILITIES[12].to_string());
        }
        if self.cfg.close_early {
            capabilities.push(CAPABILITIES[13].to_string());
        }
        let create = SessionCreate {
            client: self.cfg.client_name.clone(),
            displays: self.b.capture.displays(),
            modes,
            mode: self.cfg.mode,
            input_backend: if self.cfg.mode.posts_nothing() {
                "dry-run".into()
            } else {
                self.b.input.name().into()
            },
            target_app,
            capabilities,
            drive_consent: (self.cfg.mode == Mode::Drive).then_some(self.cfg.drive_consent),
            platform: self.cfg.platform.clone(),
            standby: self.cfg.standby,
        };
        self.send(ev::SESSION_CREATE, &create)?;
        let deadline = Instant::now() + timeout;
        while Instant::now() < deadline {
            if let Some(BrainEvent::SessionCreated(c)) = self.pump(deadline - Instant::now())? {
                return Ok(c);
            }
        }
        Err("no session.created from the brain".into())
    }

    pub fn send_text(&mut self, text: &str) -> Result<(), String> {
        self.send(ev::INPUT_TEXT_APPEND, &json!({ "text": text }))
    }

    /// Send speech (PCM16 mono 24 kHz, see [`crate::voice`]) in 100 ms
    /// media frames. The brain holds it until [`Client::end_audio`].
    pub fn send_audio(&mut self, pcm: &[u8]) -> Result<(), String> {
        if pcm.len() % 2 != 0 {
            return Err("audio must be whole PCM16 samples".into());
        }
        if self.stopped {
            return Ok(());
        }
        for chunk in pcm.chunks(crate::voice::CHUNK_BYTES) {
            // Its own count: screen frames' `seq` keeps meaning frames.
            self.audio_seq = self.audio_seq.wrapping_add(1);
            let frame = media::encode(MediaKind::AudioIn, self.now(), self.audio_seq, chunk);
            self.t.send_binary(frame)?;
        }
        Ok(())
    }

    /// The end of an utterance: the brain transcribes what it was sent and
    /// starts the request.
    pub fn end_audio(&mut self) -> Result<(), String> {
        self.end_audio_peeked(None)
    }

    /// [`Self::end_audio`], naming the byte length of an earlier peek of
    /// this utterance that no speech followed: the brain may reuse its
    /// transcript (protocol `InputAudioEnd`).
    pub fn end_audio_peeked(&mut self, peeked: Option<usize>) -> Result<(), String> {
        if self.stopped {
            return Ok(());
        }
        match peeked.filter(|n| (2..=u32::MAX as usize).contains(n)) {
            Some(n) => self.send(ev::INPUT_AUDIO_END, &json!({ "peeked": n })),
            None => self.send(ev::INPUT_AUDIO_END, &json!({})),
        }
    }

    /// Hands-free, in a session of its own: ask the brain to start
    /// transcribing the audio sent so far. Nothing is planned or run from it.
    pub fn peek_audio(&mut self) -> Result<(), String> {
        if self.stopped {
            return Ok(());
        }
        self.send(ev::INPUT_AUDIO_PEEK, &json!({}))
    }

    /// On a peek's session: wait up to `timeout` for one message and give the
    /// peeked length of an `input.audio.complete` addressed to this session.
    /// Any other message, or one for another session, is not an answer.
    pub fn await_complete(&mut self, timeout: Duration) -> Result<Option<usize>, String> {
        let text = match self.t.recv(timeout)? {
            Some(Incoming::Text(t)) => t,
            Some(Incoming::Closed) => return Err("brain closed the session".into()),
            None | Some(Incoming::Binary(_)) => return Ok(None),
        };
        let Ok(env) = serde_json::from_str::<crate::protocol::Envelope>(&text) else {
            return Ok(None);
        };
        if env.kind != ev::INPUT_AUDIO_COMPLETE || self.session.is_none() || env.session != self.session {
            return Ok(None);
        }
        Ok(serde_json::from_value::<crate::protocol::AudioComplete>(env.data)
            .ok()
            .map(|done| done.peeked))
    }

    /// Capture and send one frame if the scope allows it, then the target's
    /// element table (Private mode). Returns whether a frame was sent.
    pub fn capture_once(&mut self) -> Result<bool, String> {
        self.capture(false)
    }

    /// [`Self::capture_once`] that also checks the user's input after the
    /// grab, which can take seconds on Wayland: a Stop pressed meanwhile
    /// shares nothing. For a run's first frame, before any request.
    pub fn capture_first(&mut self) -> Result<bool, String> {
        self.capture(true)
    }

    fn capture(&mut self, poll_after_grab: bool) -> Result<bool, String> {
        if self.stopped || self.guard.tripped().is_some() {
            return Ok(false);
        }
        let display = self.cfg.scope.display();
        let bounds = self.b.capture.display_bounds(display).ok_or("unknown display")?;
        let windows = self.b.capture.windows();
        let plan = match privacy::plan_capture(&self.cfg.scope, bounds, &windows) {
            Ok(p) => p,
            Err(why) => {
                self.log.push(format!("no frame: {why:?}"));
                return Ok(false);
            }
        };
        let t = Instant::now();
        let frame = self.b.capture.grab(display, &plan)?;
        // The newest brain event read before the pixels were acquired: the
        // grab's start, or earlier for a buffered stream frame (Wayland).
        let after_brain_ts = match self.b.capture.last_acquired() {
            Acquired::DuringGrab => self.brain_ts_before(t),
            Acquired::At(a) => self.brain_ts_before(a.min(t)),
            // Pixels of unknown age: the brain treats the frame as older
            // than any boundary (no hosted model sees it while masked).
            Acquired::Unknown => None,
        };
        self.timings.grab_ms.push(timing::ms(t));
        if poll_after_grab {
            self.poll_user()?;
            if self.stopped {
                return Ok(false);
            }
        }
        if !self.guard.allow(frame.owner, self.b.probe.as_ref()) {
            self.log
                .push(format!("capture stopped: {}", self.guard.tripped().unwrap_or("guard")));
            return Ok(false);
        }
        self.seq += 1;
        let seq = self.seq;
        let size = [frame.width, frame.height];
        let t = Instant::now();
        self.timings.frame_bytes.push(frame.jpeg.len());
        self.t
            .send_binary(media::encode(MediaKind::ScreenFrame, self.now(), seq, &frame.jpeg))?;
        let private = plan.keep.is_some();
        let meta = FrameMeta {
            seq,
            width: frame.width,
            height: frame.height,
            display,
            scale: frame.width as f64 / plan.region[2],
            changed_rect: None,
            region: private.then_some(plan.region),
            windows: plan.windows,
            after_brain_ts,
        };
        self.send(ev::FRAME_META, &meta)?;
        self.timings.send_ms.push(timing::ms(t));
        self.frames.push_back((
            seq,
            Mapping {
                region: plan.region,
                frame: size,
            },
        ));
        while self.frames.len() > KEEP_FRAMES {
            self.frames.pop_front();
        }
        if let Some(target) = self.binding() {
            let t = Instant::now();
            self.send_table(target, seq, plan.region, size, poll_after_grab)?;
            self.timings.table_ms.push(timing::ms(t));
        }
        Ok(true)
    }

    /// `poll`: check the user's input after the tree walk (which can take a
    /// while) and send nothing if they stopped meanwhile.
    fn send_table(
        &mut self,
        target: TargetBinding,
        seq: u32,
        region: [f64; 4],
        size: [u32; 2],
        poll: bool,
    ) -> Result<(), String> {
        let tree = self.b.ax.tree(target, region, size)?;
        if poll {
            self.poll_user()?;
            if self.stopped {
                return Ok(());
            }
        }
        let (elements, truncated) = privacy::element_table(&tree, target, size);
        if self.last_table.as_ref() == Some(&(elements.clone(), size))
            && let Some((table, _)) = self.tables.back()
        {
            let table = table.clone();
            return self.send(
                ev::AX_ELEMENTS,
                &AxElements {
                    table,
                    frame_seq: seq,
                    frame: size,
                    elements: None,
                    truncated: None,
                    unchanged: Some(true),
                },
            );
        }
        self.table_serial += 1;
        let table = format!("t{}", self.table_serial);
        self.tables.push_back((table.clone(), elements.clone()));
        while self.tables.len() > KEEP_TABLES {
            self.tables.pop_front();
        }
        self.last_table = Some((elements.clone(), size));
        self.send(
            ev::AX_ELEMENTS,
            &AxElements {
                table,
                frame_seq: seq,
                frame: size,
                elements: Some(elements),
                truncated: truncated.then_some(true),
                unchanged: None,
            },
        )
    }

    /// Receive and handle at most one message.
    pub fn pump(&mut self, timeout: Duration) -> Result<Option<BrainEvent>, String> {
        let text = match self.t.recv(timeout)? {
            None | Some(Incoming::Binary(_)) => return Ok(None), // agent voice: not in this skeleton
            Some(Incoming::Closed) => return Err("brain closed the session".into()),
            Some(Incoming::Text(t)) => t,
        };
        let (event, ts) = BrainEvent::parse_with_ts(&text)?;
        if ts > self.brain_ts {
            self.brain_ts = ts;
            self.brain_reads.push_back((Instant::now(), ts));
            while self.brain_reads.len() > BRAIN_READS_KEPT {
                self.brain_reads.pop_front();
            }
        }
        self.handle(&event)?;
        Ok(Some(event))
    }

    fn handle(&mut self, event: &BrainEvent) -> Result<(), String> {
        match event {
            BrainEvent::SessionCreated(c) => self.session = Some(c.session.clone()),
            BrainEvent::Label(l) => self.labels.push(l.label.clone()),
            BrainEvent::Say(s) => self.said.push(s.text.clone()),
            BrainEvent::Error(e) => self.log.push(format!("brain error {}: {}", e.code, e.message)),
            BrainEvent::Commands(c) => {
                let mut results: Vec<CommandResult> = Vec::new();
                self.taken_over = false;
                for (i, cmd) in c.cmds.iter().enumerate() {
                    // In flight: this command and the ones after it.
                    self.in_flight = c.cmds[i..].iter().map(|c| c.cmd_id.clone()).collect();
                    // The user moves first: a takeover or Esc twice since the
                    // last command (or during a pending action, which
                    // `finish` read) NACKs the rest, which then never run.
                    if std::mem::take(&mut self.taken_over) || self.poll_user()? != Decision::Ignore {
                        let at = self.now();
                        results.extend(c.cmds[i..].iter().map(|c| CommandResult {
                            cmd_id: c.cmd_id.clone(),
                            ok: false,
                            at,
                            error: Some("bad_command: interrupted by the user".into()),
                            observed: None,
                        }));
                        break;
                    }
                    results.push(self.execute(cmd));
                }
                self.in_flight.clear();
                self.results.extend(results.iter().cloned());
                self.send(ev::COMMAND_RESULTS, &CommandResults { results })?;
            }
            BrainEvent::ConfirmRequest(r) => {
                let approved = self.cfg.confirm == ConfirmPolicy::Approve && !self.stopped;
                self.log.push(format!("confirm {:?}: {}", approved, r.summary));
                self.send(
                    ev::CONFIRM_REPLY,
                    &ConfirmReply {
                        confirm_id: r.confirm_id.clone(),
                        approved,
                    },
                )?;
            }
            // A standby session reads no app's elements and may not answer.
            BrainEvent::AxQuery(_) if self.cfg.standby => self.log.push("standby: element query ignored".into()),
            BrainEvent::AxQuery(q) => {
                // Only the bound target's elements; without one, nothing (no other app is read).
                let (elements, frame) = match (self.binding(), self.frames.back().map(|(_, m)| *m)) {
                    (Some(target), Some(m)) => {
                        let tree = self.b.ax.tree(target, m.region, m.frame)?;
                        (privacy::element_table(&tree, target, m.frame).0, Some(m.frame))
                    }
                    _ => (Vec::new(), None),
                };
                let app = match &self.cfg.scope {
                    CaptureScope::Private { name, .. } => Some(name.clone()),
                    CaptureScope::FullScreen { .. } => None,
                };
                self.send(
                    ev::AX_RESULT,
                    &AxResult {
                        query_id: q.query_id.clone(),
                        app,
                        elements,
                        frame,
                    },
                )?;
            }
            BrainEvent::TaskUpdated(_) | BrainEvent::AudioComplete(_) | BrainEvent::Other(_) => {}
        }
        Ok(())
    }

    fn execute(&mut self, c: &WireCommand) -> CommandResult {
        let t = Instant::now();
        let outcome = self.run(c);
        self.timings.command_ms.push(timing::ms(t));
        let at = self.now();
        match outcome {
            Ok(observed) => CommandResult {
                cmd_id: c.cmd_id.clone(),
                ok: true,
                at,
                error: None,
                observed: Some(observed),
            },
            Err(error) => CommandResult {
                cmd_id: c.cmd_id.clone(),
                ok: false,
                at,
                error: Some(error),
                observed: None,
            },
        }
    }

    fn run(&mut self, c: &WireCommand) -> Result<Value, String> {
        if self.stopped {
            return Err("bad_command: stopped by the user".into());
        }
        let line = lines::parse(&c.line).map_err(|e| format!("bad_command: {e}"))?;
        // Standby runs only system actions (open, volume, Bluetooth, Wi-Fi,
        // media): it has no frame, so nothing that aims at the screen.
        if self.cfg.standby && !line.is_system() {
            return Err("bad_command: a standby session runs system actions only".into());
        }
        if !line.posts_input() {
            return Ok(json!({ "via": "noop" }));
        }
        let target = self.binding();
        // Background mode acts only inside a bound app, except system
        // actions, which act on no app (a full-screen session can open one).
        let bound = target.is_some() || line.is_system();
        safety::check_mode(self.cfg.mode, c.mode, self.cfg.drive_consent, bound)?;
        if line.is_element() {
            return self.run_element(c, &line);
        }
        if matches!(&line, Line::Release { key } if key == "all") {
            if self.cfg.mode == Mode::DryRun {
                return Ok(json!({ "via": "dry-run", "planned": ["release all"] }));
            }
            // The brain's own `release all` ends a drag where the pointer is.
            let released = self.release(false);
            return Ok(json!({ "via": "hid-events", "released": released }));
        }
        if let Line::Open { target } = &line {
            if let Some(address) = &c.address {
                return self.open_address_in(target, address);
            }
            return self.open(target, c.app_only == Some(true));
        }
        if let Line::Quit { target } = &line {
            if !matches!(self.cfg.scope, CaptureScope::FullScreen { .. }) {
                return Err("off_target_app".into());
            }
            if self.cfg.mode == Mode::DryRun {
                return Ok(json!({ "via": "dry-run", "planned": ["quit"] }));
            }
            let via = self.launcher.quit(target)?;
            return Ok(json!({ "via": via }));
        }
        if let Line::Minimise { target } = &line {
            if !matches!(self.cfg.scope, CaptureScope::FullScreen { .. }) {
                return Err("off_target_app".into());
            }
            if self.cfg.mode == Mode::DryRun {
                return Ok(json!({ "via": "dry-run", "planned": ["minimise"] }));
            }
            let via = self.launcher.minimise(target)?;
            return Ok(json!({ "via": via }));
        }
        if let Line::Volume { change } = &line {
            if self.cfg.mode == Mode::DryRun {
                // Like `bluetooth`, the plan leaves the device name out.
                let planned = match change {
                    Volume::Output(_) => "volume output".to_string(),
                    other => other.to_string(),
                };
                return Ok(json!({ "via": "dry-run", "planned": [planned] }));
            }
            if let Volume::Output(device) = change {
                let running = if c.exact == Some(true) {
                    self.launcher.audio_output_exact(device)?
                } else {
                    self.launcher.audio_output(device)?
                };
                return self.finish(running);
            }
            // Read around the change: the brain shows "45% -> 35%" and
            // offers Undo (set back to `before`) only when both are known.
            let before = self.launcher.volume_level();
            // The read can take a moment: a Stop or takeover meanwhile wins,
            // and the change never runs.
            match self.poll_user() {
                Err(e) => {
                    self.taken_over = true;
                    return Err(e);
                }
                Ok(Decision::Interrupt) if !self.stopped => {
                    self.taken_over = true;
                    return Err("bad_command: interrupted by the user".into());
                }
                Ok(_) => {}
            }
            if self.stopped {
                return Err("bad_command: stopped by the user".into());
            }
            let via = self.launcher.volume(change)?;
            let mut observed = json!({ "via": via });
            if let (Some(b), Some(a)) = (before, self.launcher.volume_level()) {
                observed["before"] = b.to_json();
                observed["after"] = a.to_json();
            }
            return Ok(observed);
        }
        if let Line::Media { op } = &line {
            // Music acts on the whole computer: never from a Private session
            // bound to one app, whatever the brain sends.
            if matches!(self.cfg.scope, CaptureScope::Private { .. }) {
                return Err("bad_command: music control needs a full-screen session".into());
            }
            if self.cfg.mode == Mode::DryRun {
                return Ok(json!({ "via": "dry-run", "planned": [op.to_string()] }));
            }
            let running = self.launcher.media(op)?;
            return self.finish(running);
        }
        if let Line::Wifi { op } = &line {
            if self.cfg.mode == Mode::DryRun {
                return Ok(json!({ "via": "dry-run", "planned": [op.to_string()] }));
            }
            let running = self.launcher.wifi(op)?;
            return self.finish(running);
        }
        if let Line::Bluetooth { connect, device } = &line {
            if self.cfg.mode == Mode::DryRun {
                let what = if *connect { "connect" } else { "disconnect" };
                return Ok(json!({ "via": "dry-run", "planned": [format!("bluetooth {what}")] }));
            }
            let running = if c.exact == Some(true) {
                self.launcher.bluetooth_exact(*connect, device)?
            } else {
                self.launcher.bluetooth(*connect, device)?
            };
            return self.finish(running);
        }
        let seq = c.frame_seq.or(c.seq).ok_or("no_frame_mapping")?;
        let mapping = self
            .frames
            .iter()
            .find(|(s, _)| *s == seq)
            .map(|(_, m)| *m)
            .ok_or("no_frame_mapping")?;
        let events = plan::plan(&line, &mapping)?;
        if self.cfg.mode == Mode::DryRun {
            let planned: Vec<String> = events.iter().map(ToString::to_string).collect();
            return Ok(json!({ "via": "dry-run", "planned": planned }));
        }
        match self.b.input.post(&events, self.cfg.mode, target) {
            Ok(via) => Ok(json!({ "via": via })),
            Err(e) => {
                // Part of the events may have gone out: let go of anything
                // the agent still holds before reporting the failure.
                let released = self.release_input();
                if !released.is_empty() {
                    self.log.push(format!("released after a failed post: {released:?}"));
                }
                Err(e)
            }
        }
    }

    /// Let go of every key and button the agent holds (drive mode), as a stop
    /// does: a held mouse button goes back to where it went down first.
    /// Returns the names released; a failure is logged, never fatal.
    pub fn release_input(&mut self) -> Vec<String> {
        self.release(true)
    }

    fn release(&mut self, back: bool) -> Vec<String> {
        if self.cfg.mode.posts_nothing() {
            return Vec::new();
        }
        let res = if back {
            self.b.input.let_go()
        } else {
            self.b.input.release_all()
        };
        match res {
            Ok(names) => names,
            Err(e) => {
                self.log.push(format!("release failed: {e}"));
                Vec::new()
            }
        }
    }

    /// The OS user-input monitor, polled between brain messages and before
    /// every command.
    pub fn set_launcher(&mut self, launcher: Box<dyn Launcher>) {
        self.launcher = launcher;
    }

    pub fn set_user_monitor(&mut self, monitor: UserMonitor) {
        self.monitor = Some(monitor);
    }

    /// Feed everything the user did since the last poll to the session.
    /// Returns the strongest decision (KillAll over Interrupt over Ignore).
    pub fn poll_user(&mut self) -> Result<Decision, String> {
        let events = match self.monitor.as_mut() {
            Some(m) => m(),
            None => return Ok(Decision::Ignore),
        };
        let mut strongest = Decision::Ignore;
        for e in events {
            match self.on_user_event(e)? {
                Decision::KillAll => strongest = Decision::KillAll,
                Decision::Interrupt if strongest == Decision::Ignore => strongest = Decision::Interrupt,
                _ => {}
            }
        }
        Ok(strongest)
    }

    /// `open "name"`: no input events. A session with a target app opens only
    /// that app (`Notepad` is `notepad.exe`). Dry-run plans it; the clients
    /// without a launcher (`NoLauncher`) say so instead of acknowledging it.
    /// Wait for a background system action (BlueZ or the output switch can
    /// take seconds) while reading the stop shortcut; on Stop cancel it so
    /// it never lands afterwards.
    fn finish(&mut self, mut running: Box<dyn crate::backend::Pending>) -> Result<Value, String> {
        loop {
            // Read the shortcut before taking a result: a Stop queued while
            // the action finished still cancels (and so undoes) it.
            match self.poll_user() {
                Err(e) => {
                    // The user's input was read but its NACK could not be
                    // sent (brain gone): treat it as a takeover all the same.
                    let _ = running.cancel();
                    self.taken_over = true;
                    return Err(e);
                }
                // A takeover NACKed this command: the brain has moved on,
                // so the action must not land (or stay) afterwards.
                Ok(Decision::Interrupt) if !self.stopped => {
                    let note = running.cancel();
                    self.taken_over = true;
                    return Err(with_note("bad_command: interrupted by the user", note));
                }
                Ok(_) => {}
            }
            if self.stopped {
                let note = running.cancel();
                return Err(with_note("bad_command: stopped by the user", note));
            }
            if let Some(done) = running.poll() {
                let via = done?;
                let mut observed = json!({ "via": via });
                if let Some(Value::Object(extra)) = running.observed() {
                    for (k, v) in extra {
                        if k != "via" {
                            observed[k] = v;
                        }
                    }
                }
                return Ok(observed);
            }
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
    }

    /// `open "Browser"` with an `address`: full-screen sessions only, a
    /// plain https address, never the address as the app name.
    fn open_address_in(&self, name: &str, address: &str) -> Result<Value, String> {
        if !matches!(self.cfg.scope, CaptureScope::FullScreen { .. }) {
            return Err("bad_command: an address in a named browser needs a full-screen session".into());
        }
        let plain = address.starts_with("https://")
            && address.len() <= 200
            && !address.chars().any(|c| c.is_control() || c.is_whitespace() || c == '"');
        if !plain || name.contains("://") {
            return Err("bad_command: open takes a browser name and a plain https address".into());
        }
        if self.cfg.mode == Mode::DryRun {
            return Ok(json!({ "via": "dry-run", "planned": ["open"] }));
        }
        let via = self.launcher.open_address_in(name, address)?;
        Ok(json!({ "via": via }))
    }

    fn open(&self, name: &str, app_only: bool) -> Result<Value, String> {
        let app = |s: &str| s.trim().to_lowercase().trim_end_matches(".exe").to_string();
        let scope = match &self.cfg.scope {
            CaptureScope::Private { name: target, .. } => {
                if app(name) != app(target) {
                    return Err("off_target_app".into());
                }
                // A package alias could launch a different installation.
                OpenScope::Private
            }
            CaptureScope::FullScreen { .. } if app_only => OpenScope::AppOnly,
            CaptureScope::FullScreen { .. } => OpenScope::Normal,
        };
        if self.cfg.mode == Mode::DryRun {
            return Ok(json!({ "via": "dry-run", "planned": ["open"] }));
        }
        let via = self.launcher.open(name, scope)?;
        Ok(json!({ "via": via }))
    }

    fn run_element(&mut self, c: &WireCommand, line: &Line) -> Result<Value, String> {
        let target = self.binding().ok_or("no_target_app")?;
        let r = c.element.as_ref().ok_or("bad_command: element line without a table")?;
        let n = match line {
            Line::PressElement { n } | Line::TypeElement { n, .. } | Line::FocusElement { n } => *n,
            _ => unreachable!(),
        };
        if n != r.n {
            return Err("bad_command: element id differs from the table reference".into());
        }
        let (_, table) = self.tables.iter().find(|(t, _)| *t == r.table).ok_or("stale_target")?;
        let el = table.iter().find(|e| e.n == Some(n)).cloned().ok_or("stale_target")?;
        // Re-read: the element must still be there with the same role, name and frame.
        let m = self.frames.back().map(|(_, m)| *m).ok_or("no_frame_mapping")?;
        let tree = self.b.ax.tree(target, m.region, m.frame)?;
        let (now, _) = privacy::element_table(&tree, target, m.frame);
        let same = |e: &AxElement| {
            e.role == el.role
                && (
                    e.title.as_ref(),
                    e.label.as_ref(),
                    e.placeholder.as_ref(),
                    e.id.as_ref(),
                ) == (
                    el.title.as_ref(),
                    el.label.as_ref(),
                    el.placeholder.as_ref(),
                    el.id.as_ref(),
                )
                && (e.x - el.x).abs() <= 1
                && (e.y - el.y).abs() <= 1
                && (e.w - el.w).abs() <= 1
                && (e.h - el.h).abs() <= 1
        };
        let current = now.into_iter().find(same).ok_or("stale_target")?;
        let action = match line {
            Line::PressElement { .. } => AxAction::Press,
            Line::FocusElement { .. } => AxAction::Focus,
            Line::TypeElement { text, .. } => AxAction::Insert(text.clone()),
            _ => unreachable!(),
        };
        if current.enabled == Some(false) && action != AxAction::Focus {
            return Err("element_disabled".into());
        }
        let read_back = json!({ "role": current.role, "title": current.title, "label": current.label });
        if self.cfg.mode == Mode::DryRun {
            let verb = match action {
                AxAction::Press => "press",
                AxAction::Focus => "focus",
                AxAction::Insert(_) => "insert",
            };
            return Ok(json!({ "via": "dry-run", "planned": [format!("ax {verb} #{n}")], "element": read_back }));
        }
        let via = self.b.ax.act(target, &current, &action)?;
        Ok(json!({ "via": via, "element": read_back }))
    }

    /// Feed one user input event from the OS monitor. Esc twice stops the
    /// session for good; other user input NACKs what is in flight.
    ///
    /// Takeover follows the macOS client: it applies while commands are in
    /// flight or the agent holds a key or button, and not in background or
    /// guide mode (the user keeps working elsewhere there). Esc twice applies
    /// in every mode. Both let go of whatever the agent holds.
    pub fn on_user_event(&mut self, e: UserEvent) -> Result<Decision, String> {
        let interrupts = !matches!(self.cfg.mode, Mode::Background | Mode::Guide);
        let busy = interrupts && (!self.in_flight.is_empty() || !self.b.input.held().is_empty());
        let d = self.arbiter.observe(e, busy);
        let scope = match d {
            Decision::Ignore => return Ok(d),
            Decision::Interrupt => NackScope::UserInput,
            Decision::KillAll => {
                self.stopped = true;
                NackScope::Escape
            }
        };
        let released = self.release_input();
        let nack = InputNack {
            scope,
            cmd_ids: self.in_flight.clone(),
            released,
        };
        self.send(ev::INPUT_NACK, &nack)?;
        Ok(d)
    }

    /// `client.state` with the pointer and held keys. `frontmost` is the
    /// frontmost app instance; only the target's name is ever sent.
    pub fn send_state(
        &mut self,
        held: Vec<String>,
        pointer: Point,
        frontmost: Option<TargetBinding>,
    ) -> Result<(), String> {
        let state = ClientState {
            held,
            frontmost_app: privacy::frontmost_for_wire(frontmost, &self.cfg.scope),
            pointer,
            drive_consent: (self.cfg.mode == Mode::Drive).then_some(self.cfg.drive_consent),
        };
        self.send(ev::CLIENT_STATE, &state)
    }
}

/// Exit, an error or a panic: never leave a key or button down.
impl<T: Transport> Drop for Client<T> {
    fn drop(&mut self) {
        let _ = self.release_input();
    }
}

/// A stopped action's error, with the undo's note when it could not be
/// confirmed, so the user hears to check rather than assume it was undone.
fn with_note(error: &str, note: Option<String>) -> String {
    match note {
        Some(note) => format!("{error}; {note}"),
        None => error.to_string(),
    }
}
