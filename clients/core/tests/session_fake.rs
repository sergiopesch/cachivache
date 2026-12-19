//! A whole client session against a scripted brain in memory, with the fake
//! OS backends. Nothing on this machine is captured or touched.

use std::time::Duration;

use freefall_client_core::backend::{Acquired, OpenScope};
use freefall_client_core::fakes::{self, FakeHandles};
use freefall_client_core::media;
use freefall_client_core::privacy::{AxNode, CaptureScope, TargetBinding};
use freefall_client_core::protocol::*;
use freefall_client_core::safety::{ConfirmPolicy, Decision, UserEvent, UserEventKind};
use freefall_client_core::transport::{Incoming, MemTransport, Transport, mem_pair};
use freefall_client_core::{Client, ClientConfig};
use serde_json::{Value, json};

const APP: TargetBinding = TargetBinding {
    pid: 4242,
    start_time: 1,
};
const T: Duration = Duration::from_millis(200);

struct Brain(MemTransport);

impl Brain {
    fn say(&mut self, kind: &str, data: Value) {
        let env = json!({"type": kind, "id": "evt_b", "session": "s_1", "ts": 1.0, "data": data});
        self.0.send_text(env.to_string()).unwrap();
    }
    /// The next text event from the client (binary frames are returned as `media`).
    fn next(&mut self) -> (String, Value) {
        match self.0.recv(T).unwrap().expect("client sent nothing") {
            Incoming::Text(t) => {
                let v: Value = serde_json::from_str(&t).unwrap();
                (v["type"].as_str().unwrap().to_string(), v["data"].clone())
            }
            Incoming::Binary(b) => {
                let (kind, _, seq, _) = media::decode(&b).unwrap();
                ("media".into(), json!({"kind": kind as u8, "seq": seq}))
            }
            Incoming::Closed => panic!("closed"),
        }
    }
    fn expect(&mut self, kind: &str) -> Value {
        let (k, d) = self.next();
        assert_eq!(k, kind, "{d}");
        d
    }
    fn idle(&mut self) -> bool {
        self.0.recv(Duration::from_millis(20)).unwrap().is_none()
    }
}

fn session(mode: Mode, private: bool) -> (Client<MemTransport>, Brain, FakeHandles) {
    let (client_end, brain_end) = mem_pair();
    let (backends, handles) = fakes::backends(private.then_some(APP));
    let mut cfg = ClientConfig::new("freefall-test/0.1");
    cfg.mode = mode;
    if private {
        cfg.scope = CaptureScope::Private {
            display: 1,
            binding: APP,
            name: "FixtureApp".into(),
        };
    }
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "freefall/0.2"}));
    let mut c = Client::new(cfg, client_end, backends);
    c.set_launcher(Box::new(handles.launcher()));
    c.start(Duration::from_secs(1)).unwrap();
    let create = brain.expect("session.create");
    assert_eq!(create["mode"], json!(mode.as_str()));
    (c, brain, handles)
}

fn command(brain: &mut Brain, c: &mut Client<MemTransport>, cmds: Value) -> Vec<Value> {
    brain.say("computer.commands", json!({ "cmds": cmds }));
    c.pump(T).unwrap();
    brain.expect("computer.command.results")["results"]
        .as_array()
        .unwrap()
        .clone()
}

fn button(title: &str, rect: [i64; 4], enabled: bool) -> AxNode {
    AxNode {
        role: "button".into(),
        title: Some(title.into()),
        enabled,
        owner: Some(APP),
        rect,
        ..Default::default()
    }
}

#[test]
fn full_screen_dry_run_plans_and_posts_nothing() {
    let (mut c, mut brain, h) = session(Mode::DryRun, false);
    assert!(c.capture_once().unwrap());
    assert_eq!(brain.expect("media")["seq"], json!(1));
    let meta = brain.expect("media.frame.meta");
    assert_eq!((meta["width"].clone(), meta.get("region")), (json!(1280), None));
    assert!(brain.idle(), "no element table without a bound target");
    let r = command(
        &mut brain,
        &mut c,
        json!([
            {"cmd_id": "c1", "line": "click 640 360", "frame_seq": 1, "mode": "dry-run"},
            {"cmd_id": "c2", "line": "type \"hello\"", "frame_seq": 1, "mode": "dry-run"},
            {"cmd_id": "c3", "line": "say \"hi\"", "frame_seq": 1, "mode": "dry-run"},
            {"cmd_id": "c4", "line": "click 640 360", "frame_seq": 99, "mode": "dry-run"},
            {"cmd_id": "c5", "line": "click 640 360", "frame_seq": 1, "mode": "drive"},
            {"cmd_id": "c6", "line": "press #1", "frame_seq": 1, "mode": "dry-run", "element": {"table": "t1", "n": 1}},
        ]),
    );
    assert_eq!(r[0]["observed"]["via"], json!("dry-run"));
    assert_eq!(
        r[0]["observed"]["planned"],
        json!(["mouse_move 640.5 360.5", "mouse_down left", "mouse_up left"])
    );
    assert_eq!(r[1]["observed"]["planned"], json!(["unicode 5 chars"]));
    assert_eq!(r[2]["observed"]["via"], json!("noop"));
    assert_eq!(r[3]["error"], json!("no_frame_mapping"));
    assert!(r[4]["error"].as_str().unwrap().starts_with("bad_command: mode drive"));
    assert_eq!(r[5]["error"], json!("no_target_app"));
    assert!(h.posted.borrow().is_empty(), "dry-run never posts");
    assert!(h.ax_reads.borrow().is_empty(), "no app is read without a target");
}

#[test]
fn confirmations_are_denied_and_queries_never_read_other_apps() {
    let (mut c, mut brain, h) = session(Mode::DryRun, false);
    assert_eq!(c.cfg.confirm, ConfirmPolicy::Deny);
    brain.say(
        "confirm.request",
        json!({"confirm_id": "k1", "cmd_id": "c1", "summary": "press return (send)", "countdown_s": 60}),
    );
    c.pump(T).unwrap();
    assert_eq!(
        brain.expect("confirm.reply"),
        json!({"confirm_id": "k1", "approved": false})
    );
    brain.say("ax.query", json!({"query_id": "q1"}));
    c.pump(T).unwrap();
    assert_eq!(
        brain.expect("ax.result"),
        json!({"query_id": "q1", "app": null, "elements": []})
    );
    assert!(h.ax_reads.borrow().is_empty());
}

#[test]
fn private_background_session_acts_on_the_target_without_the_pointer() {
    let (mut c, mut brain, h) = session(Mode::Background, true);
    h.tree.borrow_mut().extend([
        button("Search", [600, 300, 80, 30], true),
        button("Later", [100, 100, 80, 30], false),
    ]);
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    let meta = brain.expect("media.frame.meta");
    assert_eq!(meta["region"], json!([92.0, 92.0, 816.0, 516.0]));
    assert_eq!(meta["windows"], json!(1));
    let table = brain.expect("ax.elements");
    assert_eq!(table["table"], json!("t1"));
    assert_eq!(table["elements"][0]["title"], json!("Search"));
    assert_eq!(table["elements"][1]["enabled"], json!(false));
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    brain.expect("media.frame.meta");
    assert_eq!(brain.expect("ax.elements")["unchanged"], json!(true));

    let el = |n| json!({"table": "t1", "n": n});
    let r = command(
        &mut brain,
        &mut c,
        json!([
            {"cmd_id": "c1", "line": "press #1", "frame_seq": 2, "mode": "background", "element": el(1)},
            {"cmd_id": "c2", "line": "type #1 \"Jev\"", "frame_seq": 2, "mode": "background", "element": el(1)},
            {"cmd_id": "c3", "line": "press #2", "frame_seq": 2, "mode": "background", "element": el(2)},
            {"cmd_id": "c4", "line": "press #1", "frame_seq": 2, "mode": "background", "element": {"table": "t9", "n": 1}},
            {"cmd_id": "c5", "line": "click 10 10", "frame_seq": 2, "mode": "background"},
        ]),
    );
    assert_eq!(r[0]["observed"]["via"], json!("ax-press"));
    assert_eq!(r[1]["observed"]["via"], json!("ax-insert"));
    assert_eq!(r[2]["error"], json!("element_disabled"));
    assert_eq!(r[3]["error"], json!("stale_target"));
    assert_eq!(r[4]["observed"]["via"], json!("pid-events"));
    assert_eq!(h.acted.borrow().len(), 2);
    assert!(h.posted.borrow().iter().all(|(m, _)| *m == Mode::Background));

    // The element moved: the old table no longer holds.
    h.tree.borrow_mut()[0].rect = [10, 10, 80, 30];
    let r = command(
        &mut brain,
        &mut c,
        json!([{"cmd_id": "c6", "line": "press #1", "frame_seq": 2, "mode": "background", "element": el(1)}]),
    );
    assert_eq!(r[0]["error"], json!("stale_target"));
    // Queries answer with the target's elements only.
    brain.say("ax.query", json!({"query_id": "q1"}));
    c.pump(T).unwrap();
    let res = brain.expect("ax.result");
    assert_eq!(res["app"], json!("FixtureApp"));
    assert_eq!(res["elements"].as_array().unwrap().len(), 2);
    assert!(h.ax_reads.borrow().iter().all(|b| *b == APP));
}

#[test]
fn private_capture_stops_for_good_when_the_pid_is_reused() {
    let (mut c, mut brain, h) = session(Mode::DryRun, true);
    assert!(c.capture_once().unwrap());
    while !brain.idle() {}
    h.alive.borrow_mut().insert(APP.pid, 999); // same pid, another process
    assert!(!c.capture_once().unwrap());
    h.alive.borrow_mut().insert(APP.pid, APP.start_time);
    assert!(!c.capture_once().unwrap(), "latched");
    assert!(brain.idle(), "nothing sent after the guard tripped");
    assert_eq!(*h.grabs.borrow(), 2);
    assert!(c.log.iter().any(|l| l.contains("pid was reused")));
}

#[test]
fn escape_twice_nacks_and_stops_every_later_command() {
    let (mut c, mut brain, h) = session(Mode::Background, true);
    c.capture_once().unwrap();
    while !brain.idle() {}
    let esc = |t| UserEvent {
        kind: UserEventKind::KeyDown { escape: true },
        tag: 0,
        t,
    };
    assert_eq!(c.on_user_event(esc(1.0)).unwrap(), Decision::Ignore);
    assert_eq!(c.on_user_event(esc(1.4)).unwrap(), Decision::KillAll);
    assert_eq!(
        brain.expect("computer.input.nack"),
        json!({"scope": "escape", "cmd_ids": [], "released": []})
    );
    assert!(c.stopped());
    let r = command(
        &mut brain,
        &mut c,
        json!([{"cmd_id": "c1", "line": "click 10 10", "frame_seq": 1, "mode": "background"}]),
    );
    assert_eq!(r[0]["ok"], json!(false));
    assert!(h.posted.borrow().is_empty());
    assert!(!c.capture_once().unwrap());
}

#[test]
fn guide_mode_refuses_every_acting_command_and_posts_nothing() {
    let (mut c, mut brain, h) = session(Mode::Guide, true);
    h.tree.borrow_mut().push(button("Search", [600, 300, 80, 30], true));
    assert!(c.capture_once().unwrap());
    while !brain.idle() {}
    let el = json!({"table": "t1", "n": 1});
    // A brain (buggy or compromised) sending acting lines in guide: every one refused here.
    let r = command(
        &mut brain,
        &mut c,
        json!([
            {"cmd_id": "c1", "line": "click 10 10", "frame_seq": 1, "mode": "guide"},
            {"cmd_id": "c2", "line": "press return", "frame_seq": 1},
            {"cmd_id": "c3", "line": "type \"hi\"", "frame_seq": 1, "mode": "guide"},
            {"cmd_id": "c4", "line": "press #1", "frame_seq": 1, "mode": "guide", "element": el},
            {"cmd_id": "c5", "line": "focus #1", "frame_seq": 1, "mode": "guide", "element": el},
            {"cmd_id": "c6", "line": "scroll 10 10 0 3", "frame_seq": 1, "mode": "guide"},
            {"cmd_id": "c7", "line": "say \"It is the blue button\"", "frame_seq": 1, "mode": "guide"},
        ]),
    );
    for res in &r[..6] {
        assert_eq!(res["ok"], json!(false), "{res}");
        assert_eq!(res["error"], json!("bad_command: guide mode never acts"), "{res}");
    }
    assert_eq!(r[6]["observed"]["via"], json!("noop"), "say is not input");
    assert!(h.posted.borrow().is_empty(), "nothing posted in guide");
    assert!(h.acted.borrow().is_empty(), "no accessibility action in guide");
}

#[test]
fn session_create_carries_the_platform() {
    let (client_end, brain_end) = mem_pair();
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "freefall/0.2"}));
    let mut c = Client::new(
        ClientConfig::new("freefall-windows/0.1"),
        client_end,
        fakes::backends(None).0,
    );
    c.start(Duration::from_secs(1)).unwrap();
    let create = brain.expect("session.create");
    assert_eq!(create["platform"], json!("windows"));
    assert!(
        !create["capabilities"]
            .as_array()
            .unwrap()
            .contains(&json!("open.app_only"))
    );
    let (_, mut brain2) = {
        let (client_end, brain_end) = mem_pair();
        let mut b = Brain(brain_end);
        b.say("session.created", json!({"session": "s_2", "brain": "freefall/0.2"}));
        let mut c = Client::new(
            ClientConfig::new("freefall-test/0.1"),
            client_end,
            fakes::backends(None).0,
        );
        c.start(Duration::from_secs(1)).unwrap();
        (c, b)
    };
    assert_eq!(
        brain2.expect("session.create").get("platform"),
        None,
        "absent means macos"
    );
}

#[test]
fn linux_without_a_launcher_omits_app_only_even_in_dry_run() {
    for mode in [Mode::DryRun, Mode::Background] {
        let (client_end, brain_end) = mem_pair();
        let mut brain = Brain(brain_end);
        brain.say("session.created", json!({"session": "s_1", "brain": "freefall/0.2"}));
        let mut cfg = ClientConfig::new("freefall-linux/0.2");
        cfg.mode = mode;
        cfg.scope = CaptureScope::Private {
            display: 1,
            binding: APP,
            name: "Spotify".into(),
        };
        // Like the --fake runner, leave the default NoLauncher installed.
        let mut c = Client::new(cfg, client_end, fakes::backends(Some(APP)).0);
        c.start(T).unwrap();
        let create = brain.expect("session.create");
        assert!(
            !create["capabilities"]
                .as_array()
                .unwrap()
                .contains(&json!("open.app_only"))
        );
    }
}

#[test]
fn linux_advertises_app_only_and_keeps_plain_open_unchanged() {
    let (client_end, brain_end) = mem_pair();
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "freefall/0.2"}));
    let (backends, h) = fakes::backends(None);
    let mut cfg = ClientConfig::new("freefall-linux/0.2");
    cfg.mode = Mode::Drive;
    cfg.drive_consent = true;
    let mut c = Client::new(cfg, client_end, backends);
    c.set_launcher(Box::new(h.launcher()));
    c.start(T).unwrap();
    let create = brain.expect("session.create");
    assert!(
        create["capabilities"]
            .as_array()
            .unwrap()
            .contains(&json!("open.app_only"))
    );
    assert!(
        create["capabilities"]
            .as_array()
            .unwrap()
            .contains(&json!("open.desktop_id"))
    );
    assert!(
        create["capabilities"]
            .as_array()
            .unwrap()
            .contains(&json!("media.mpris"))
    );
    assert!(
        create["capabilities"]
            .as_array()
            .unwrap()
            .contains(&json!("open.brave_snap"))
    );
    // A web address may open only from a full-screen session.
    assert!(create["capabilities"].as_array().unwrap().contains(&json!("open.url")));
    assert!(
        create["capabilities"]
            .as_array()
            .unwrap()
            .contains(&json!("open.url_brave"))
    );
    let mut app = cmd("c1", r#"open "Spotify""#);
    app["app_only"] = json!(true);
    command(&mut brain, &mut c, json!([app, cmd("c2", r#"open "Spotify.desktop""#)]));
    assert_eq!(
        *h.opened.borrow(),
        vec![
            ("Spotify".into(), OpenScope::AppOnly),
            ("Spotify.desktop".into(), OpenScope::Normal)
        ]
    );
    // A full-screen session may ask a named app to quit.
    assert!(create["capabilities"].as_array().unwrap().contains(&json!("quit.app")));
    let results = command(&mut brain, &mut c, json!([cmd("c3", r#"quit "Brave""#)]));
    assert_eq!(results[0]["ok"], json!(true), "{results:?}");
    assert_eq!(h.opened.borrow().last().unwrap().0, "quit:Brave");
    // And to minimise one: its windows are hidden, nothing is closed.
    assert!(
        create["capabilities"]
            .as_array()
            .unwrap()
            .contains(&json!("minimise.app"))
    );
    let results = command(&mut brain, &mut c, json!([cmd("c3m", r#"minimise "Spotify""#)]));
    assert_eq!(results[0]["ok"], json!(true), "{results:?}");
    assert_eq!(h.opened.borrow().last().unwrap().0, "minimise:Spotify");
    // A full-screen session may show an address in a named browser.
    assert!(
        create["capabilities"]
            .as_array()
            .unwrap()
            .contains(&json!("open.url_in_app"))
    );
    let mut site = cmd("c4", r#"open "Firefox""#);
    site["address"] = json!("https://github.com/");
    let results = command(&mut brain, &mut c, json!([site]));
    assert_eq!(results[0]["ok"], json!(true), "{results:?}");
    assert_eq!(h.opened.borrow().last().unwrap().0, "https://github.com/ in Firefox");
    // Anything but a plain https address is refused before the launcher.
    for bad in [
        "http://github.com/",
        "https://github.com/ --new-window",
        "file:///etc/passwd",
        "github.com",
    ] {
        let mut site = cmd("c5", r#"open "Firefox""#);
        site["address"] = json!(bad);
        let results = command(&mut brain, &mut c, json!([site]));
        assert_eq!(results[0]["ok"], json!(false), "{bad}: {results:?}");
        assert_eq!(h.opened.borrow().last().unwrap().0, "https://github.com/ in Firefox");
    }
}

fn drive_session() -> (Client<MemTransport>, Brain, FakeHandles) {
    let (client_end, brain_end) = mem_pair();
    let (backends, handles) = fakes::backends(None);
    let mut cfg = ClientConfig::new("freefall-test/0.1");
    cfg.mode = Mode::Drive;
    cfg.drive_consent = true;
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "freefall/0.2"}));
    let mut c = Client::new(cfg, client_end, backends);
    c.start(Duration::from_secs(1)).unwrap();
    brain.expect("session.create");
    assert!(c.capture_once().unwrap());
    while !brain.idle() {}
    (c, brain, handles)
}

fn cmd(id: &str, line: &str) -> Value {
    json!({"cmd_id": id, "line": line, "frame_seq": 1, "mode": "drive"})
}

/// A monitor that hands out one batch of user events per poll, in order.
fn monitor(polls: Vec<Vec<UserEvent>>) -> Box<dyn FnMut() -> Vec<UserEvent>> {
    let mut polls = polls.into_iter();
    Box::new(move || polls.next().unwrap_or_default())
}

const CLICK: UserEvent = UserEvent {
    kind: UserEventKind::MouseDown,
    tag: 0,
    t: 1.0,
};

fn esc(t: f64) -> UserEvent {
    UserEvent {
        kind: UserEventKind::KeyDown { escape: true },
        tag: 0,
        t,
    }
}

#[test]
fn escape_twice_releases_what_the_agent_holds() {
    let (mut c, mut brain, h) = drive_session();
    let r = command(
        &mut brain,
        &mut c,
        json!([cmd("c1", "hold control"), cmd("c2", "hold mouse")]),
    );
    assert!(r.iter().all(|r| r["ok"] == json!(true)), "{r:?}");
    assert_eq!(h.held.borrow().names(), ["control", "mouse_left"]);
    c.on_user_event(esc(1.0)).unwrap();
    // The first Esc while the agent holds keys is already a takeover: it lets go.
    let first = brain.expect("computer.input.nack");
    assert_eq!(first["scope"], json!("user-input"));
    assert_eq!(first["released"], json!(["control", "mouse_left"]));
    assert_eq!(c.on_user_event(esc(1.3)).unwrap(), Decision::KillAll);
    assert_eq!(brain.expect("computer.input.nack")["scope"], json!("escape"));
    assert!(h.held.borrow().is_empty());
    let posted = h.posted.borrow();
    let tail: Vec<String> = posted.iter().rev().take(2).map(|(_, e)| e.to_string()).collect();
    assert_eq!(
        tail,
        ["key_up control", "mouse_up left"],
        "button up, then the key, actually posted"
    );
}

#[test]
fn a_stop_mid_drag_lets_go_where_the_button_went_down() {
    // Esc twice, a takeover or exit while the agent drags: letting go over
    // whatever the pointer was dragged onto would fire it.
    let lines = ["move 10 72", "hold mouse", "move 640 360"];
    for stop in ["esc", "exit"] {
        let (mut c, mut brain, h) = drive_session();
        let batch: Vec<Value> = lines
            .iter()
            .enumerate()
            .map(|(i, l)| cmd(&format!("c{i}"), l))
            .collect();
        let r = command(&mut brain, &mut c, json!(batch));
        assert!(r.iter().all(|r| r["ok"] == json!(true)), "{r:?}");
        let down = h.posted.borrow()[0].1.to_string(); // the move before the button went down
        if stop == "esc" {
            c.on_user_event(esc(1.0)).unwrap();
        } else {
            drop(c);
        }
        let posted = h.posted.borrow();
        let tail: Vec<String> = posted.iter().rev().take(2).rev().map(|(_, e)| e.to_string()).collect();
        assert_eq!(tail, [down.as_str(), "mouse_up left"], "{stop}");
        assert!(h.held.borrow().is_empty());
    }
    // The brain's own `release all` ends the drag where the pointer is.
    let (mut c, mut brain, h) = drive_session();
    let mut batch: Vec<Value> = lines
        .iter()
        .enumerate()
        .map(|(i, l)| cmd(&format!("c{i}"), l))
        .collect();
    batch.push(cmd("c9", "release all"));
    command(&mut brain, &mut c, json!(batch));
    let posted: Vec<String> = h.posted.borrow().iter().map(|(_, e)| e.to_string()).collect();
    assert_eq!(posted.len(), 4, "{posted:?}"); // no move back
    assert_eq!(posted[3], "mouse_up left");
}

#[test]
fn takeover_fires_while_a_batch_runs_and_the_rest_never_runs() {
    let (mut c, mut brain, h) = drive_session();
    // Nothing before c1; the user clicks before c2.
    c.set_user_monitor(monitor(vec![vec![], vec![CLICK]]));
    brain.say(
        "computer.commands",
        json!({"cmds": [cmd("c1", "hold shift"), cmd("c2", "press a"), cmd("c3", "press b")]}),
    );
    c.pump(T).unwrap();
    let nack = brain.expect("computer.input.nack");
    assert_eq!(
        nack,
        json!({"scope": "user-input", "cmd_ids": ["c2", "c3"], "released": ["shift"]})
    );
    let results = brain.expect("computer.command.results")["results"]
        .as_array()
        .unwrap()
        .clone();
    assert_eq!(results[0]["ok"], json!(true));
    for r in &results[1..] {
        assert_eq!(r["error"], json!("bad_command: interrupted by the user"));
    }
    let keys: Vec<String> = h.posted.borrow().iter().map(|(_, e)| e.to_string()).collect();
    assert_eq!(
        keys,
        ["key_down shift", "key_up shift"],
        "c2 and c3 never posted, shift let go"
    );
}

#[test]
fn escape_twice_mid_batch_stops_before_the_next_command_in_any_mode() {
    // Background: takeover is off, Esc twice still stops the batch at once.
    let (mut c, mut brain, h) = session(Mode::Background, true);
    c.capture_once().unwrap();
    while !brain.idle() {}
    c.set_user_monitor(monitor(vec![vec![], vec![esc(1.0), esc(1.2)]]));
    let bg = |id: &str, n: u32| json!({"cmd_id": id, "line": format!("click {n} {n}"), "frame_seq": 1, "mode": "background"});
    brain.say(
        "computer.commands",
        json!({"cmds": [bg("c1", 10), bg("c2", 20), bg("c3", 30)]}),
    );
    c.pump(T).unwrap();
    assert_eq!(
        brain.expect("computer.input.nack"),
        json!({"scope": "escape", "cmd_ids": ["c2", "c3"], "released": []})
    );
    let results = brain.expect("computer.command.results")["results"]
        .as_array()
        .unwrap()
        .clone();
    assert_eq!(
        results.iter().map(|r| r["ok"].as_bool().unwrap()).collect::<Vec<_>>(),
        [true, false, false]
    );
    assert!(c.stopped());
    assert_eq!(h.posted.borrow().len(), 3, "only c1's move, down and up");
    // Every later batch is refused.
    let r = command(&mut brain, &mut c, json!([bg("c4", 40)]));
    assert_eq!(r[0]["error"], json!("bad_command: stopped by the user"));
    assert_eq!(h.posted.borrow().len(), 3);
}

#[test]
fn the_runner_loop_sees_takeover_while_the_agent_holds_a_key() {
    // Between brain messages nothing is in flight; a held key still makes the agent busy.
    let (mut c, mut brain, h) = drive_session();
    command(&mut brain, &mut c, json!([cmd("c1", "hold control")]));
    c.set_user_monitor(monitor(vec![vec![CLICK]]));
    assert_eq!(c.poll_user().unwrap(), Decision::Interrupt);
    assert_eq!(brain.expect("computer.input.nack")["released"], json!(["control"]));
    assert!(h.held.borrow().is_empty());
    // Nothing held, nothing in flight: a click is the user's own business.
    c.set_user_monitor(monitor(vec![vec![CLICK]]));
    assert_eq!(c.poll_user().unwrap(), Decision::Ignore);
}

#[test]
fn background_mode_never_takes_over_but_esc_twice_still_stops() {
    let (mut c, mut brain, h) = session(Mode::Background, true);
    c.capture_once().unwrap();
    while !brain.idle() {}
    c.set_user_monitor(monitor(vec![vec![], vec![CLICK], vec![CLICK]]));
    let bg = |id: &str, line: &str| json!({"cmd_id": id, "line": line, "frame_seq": 1, "mode": "background"});
    let r = command(
        &mut brain,
        &mut c,
        json!([bg("c1", "click 10 10"), bg("c2", "click 20 20")]),
    );
    assert!(
        r.iter().all(|r| r["ok"] == json!(true)),
        "the user keeps working elsewhere: {r:?}"
    );
    assert_eq!(h.posted.borrow().len(), 6);
    c.set_user_monitor(monitor(vec![vec![esc(2.0), esc(2.2)]]));
    assert_eq!(c.poll_user().unwrap(), Decision::KillAll);
    assert!(c.stopped());
}

#[test]
fn a_failed_post_releases_and_so_do_release_all_and_exit() {
    let (mut c, mut brain, h) = drive_session();
    // Windows cuts the post short after the first event of `press control+c`.
    *h.fail_after.borrow_mut() = Some(1);
    let r = command(&mut brain, &mut c, json!([cmd("c1", "press control+c")]));
    assert_eq!(r[0]["ok"], json!(false));
    assert!(h.held.borrow().is_empty(), "control was let go");
    assert!(
        h.released.borrow().contains(&vec!["control".to_string()]),
        "{:?}",
        h.released.borrow()
    );
    assert_eq!(h.posted.borrow().last().unwrap().1.to_string(), "key_up control");
    // `release all` lets go of everything.
    command(&mut brain, &mut c, json!([cmd("c2", "hold shift")]));
    let r = command(&mut brain, &mut c, json!([cmd("c3", "release all")]));
    assert_eq!(r[0]["observed"]["released"], json!(["shift"]));
    // Exit (or an error unwinding the client) lets go too.
    command(&mut brain, &mut c, json!([cmd("c4", "hold option")]));
    drop(c);
    assert_eq!(h.released.borrow().last().unwrap(), &vec!["option".to_string()]);
    assert!(h.held.borrow().is_empty());
}

#[test]
fn open_is_planned_in_dry_run_and_never_leaves_the_target() {
    let open = |name: &str, mode: &str| json!([{"cmd_id": "c1", "line": format!("open \"{name}\""), "frame_seq": 1, "mode": mode}]);
    let (mut c, mut brain, _) = session(Mode::DryRun, false);
    let r = command(&mut brain, &mut c, open("Notepad", "dry-run"));
    assert_eq!(r[0]["observed"], json!({"via": "dry-run", "planned": ["open"]}));
    let (mut c, mut brain, h) = session(Mode::Background, true);
    let r = command(&mut brain, &mut c, open("Notepad", "background"));
    assert_eq!(r[0]["error"], json!("off_target_app"));
    assert!(h.opened.borrow().is_empty());
    let r = command(&mut brain, &mut c, open("fixtureapp.exe", "background"));
    assert_eq!(r[0]["observed"], json!({"via": "launcher"}));
    // Private mode: the launcher may only open the app, never a folder.
    assert_eq!(
        *h.opened.borrow(),
        vec![("fixtureapp.exe".to_string(), OpenScope::Private)]
    );
    assert!(h.posted.borrow().is_empty());
}

#[test]
fn explicit_app_only_never_widens_private_scope() {
    let (mut c, mut brain, h) = session(Mode::Background, true);
    let open = |name: &str| {
        json!([{
            "cmd_id": "c1", "line": format!("open \"{name}\""), "frame_seq": 1,
            "mode": "background", "app_only": true
        }])
    };
    let r = command(&mut brain, &mut c, open("Firefox"));
    assert_eq!(r[0]["error"], json!("off_target_app"));
    let r = command(&mut brain, &mut c, open("FixtureApp"));
    assert_eq!(r[0]["observed"], json!({"via": "launcher"}));
    assert_eq!(*h.opened.borrow(), vec![("FixtureApp".into(), OpenScope::Private)]);
}

#[test]
fn open_without_a_launcher_says_the_client_cannot() {
    let (mut c, mut brain, _) = session(Mode::Background, true);
    c.set_launcher(Box::new(freefall_client_core::backend::NoLauncher));
    let r = command(
        &mut brain,
        &mut c,
        json!([{"cmd_id": "c1", "line": "open \"fixtureapp.exe\"", "frame_seq": 1, "mode": "background"}]),
    );
    assert!(r[0]["error"].as_str().unwrap().starts_with("bad_command"), "{r:?}");
}

#[test]
fn volume_is_planned_in_dry_run_refused_in_guide_and_posts_no_input() {
    use freefall_client_core::lines::Volume;
    let line = |l: &str, mode: &str| json!([{"cmd_id": "c1", "line": l, "frame_seq": 1, "mode": mode}]);
    let (mut c, mut brain, h) = session(Mode::DryRun, false);
    let r = command(&mut brain, &mut c, line("volume +10", "dry-run"));
    assert_eq!(r[0]["observed"], json!({"via": "dry-run", "planned": ["volume +10"]}));
    let r = command(&mut brain, &mut c, line("volume output \"WH-1000XM4\"", "dry-run"));
    assert_eq!(
        r[0]["observed"],
        json!({"via": "dry-run", "planned": ["volume output"]})
    );
    assert!(h.volume.borrow().is_empty());
    let (mut c, mut brain, h) = session(Mode::Guide, true);
    let r = command(&mut brain, &mut c, line("volume mute", "guide"));
    assert!(r[0]["error"].as_str().unwrap().contains("guide"), "{r:?}");
    assert!(h.volume.borrow().is_empty());
    let (mut c, mut brain, h) = session(Mode::Background, true);
    for l in ["volume 30", "volume -5", "volume mute", "volume output \"TV\""] {
        let r = command(&mut brain, &mut c, line(l, "background"));
        assert_eq!(r[0]["observed"], json!({"via": "launcher"}), "{l}");
    }
    assert_eq!(
        *h.volume.borrow(),
        vec![
            Volume::Set(30),
            Volume::Step(-5),
            Volume::Mute(true),
            Volume::Output("TV".into())
        ]
    );
    assert!(h.posted.borrow().is_empty(), "no key or mouse events");
    let r = command(&mut brain, &mut c, line("volume 130", "background"));
    assert!(r[0]["error"].as_str().unwrap().starts_with("bad_command"), "{r:?}");
    c.set_launcher(Box::new(freefall_client_core::backend::NoLauncher));
    let r = command(&mut brain, &mut c, line("volume 30", "background"));
    assert!(
        r[0]["error"].as_str().unwrap().contains("cannot change the volume"),
        "{r:?}"
    );
}

#[test]
fn bluetooth_is_planned_in_dry_run_and_never_names_more_than_asked() {
    let line = |l: &str, mode: &str| json!([{"cmd_id": "c1", "line": l, "frame_seq": 1, "mode": mode}]);
    let (mut c, mut brain, h) = session(Mode::DryRun, false);
    let r = command(&mut brain, &mut c, line(r#"bluetooth connect "headphones""#, "dry-run"));
    assert_eq!(
        r[0]["observed"],
        json!({"via": "dry-run", "planned": ["bluetooth connect"]})
    );
    assert!(h.bluetooth.borrow().is_empty());
    let (mut c, mut brain, h) = session(Mode::Guide, true);
    let r = command(&mut brain, &mut c, line(r#"bluetooth connect "headphones""#, "guide"));
    assert!(r[0]["error"].as_str().unwrap().contains("guide"), "{r:?}");
    let (mut c, mut brain, h2) = session(Mode::Background, true);
    for l in [
        r#"bluetooth connect "Sony WH-1000XM5""#,
        r#"bluetooth disconnect "Sony WH-1000XM5""#,
    ] {
        let r = command(&mut brain, &mut c, line(l, "background"));
        assert_eq!(r[0]["observed"], json!({"via": "launcher"}), "{l}");
    }
    assert_eq!(
        *h2.bluetooth.borrow(),
        vec![
            (true, "Sony WH-1000XM5".to_string()),
            (false, "Sony WH-1000XM5".to_string())
        ]
    );
    assert!(h.bluetooth.borrow().is_empty() && h2.posted.borrow().is_empty());
    c.set_launcher(Box::new(freefall_client_core::backend::NoLauncher));
    let r = command(&mut brain, &mut c, line(r#"bluetooth connect "x""#, "background"));
    assert!(
        r[0]["error"].as_str().unwrap().contains("cannot use Bluetooth"),
        "{r:?}"
    );
}

#[test]
fn client_state_never_names_another_app() {
    let (mut c, mut brain, _) = session(Mode::DryRun, true);
    let other = TargetBinding { pid: 7, start_time: 7 };
    c.send_state(vec![], Point { x: 1.0, y: 2.0 }, Some(other)).unwrap();
    assert_eq!(brain.expect("client.state")["frontmost_app"], Value::Null);
    c.send_state(vec![], Point { x: 1.0, y: 2.0 }, Some(APP)).unwrap();
    assert_eq!(brain.expect("client.state")["frontmost_app"], json!("FixtureApp"));
}

#[test]
fn escape_twice_cancels_a_bluetooth_call_still_running() {
    let (mut c, mut brain, h) = session(Mode::Background, true);
    c.capture_once().unwrap();
    while !brain.idle() {}
    h.bluetooth_hangs.set(true);
    // Before the command, twice while BlueZ works, then Esc twice.
    c.set_user_monitor(monitor(vec![vec![], vec![], vec![], vec![esc(1.0), esc(1.2)]]));
    brain.say(
        "computer.commands",
        json!({"cmds": [{"cmd_id": "c1", "line": "bluetooth connect \"headphones\"", "frame_seq": 1, "mode": "background"}]}),
    );
    c.pump(T).unwrap();
    assert_eq!(
        brain.expect("computer.input.nack"),
        json!({"scope": "escape", "cmd_ids": ["c1"], "released": []})
    );
    let r = brain.expect("computer.command.results")["results"]
        .as_array()
        .unwrap()
        .clone();
    assert!(r[0]["error"].as_str().unwrap().contains("stopped by the user"), "{r:?}");
    assert_eq!(h.bluetooth_cancels.get(), 1, "the pending connect is cancelled");
    assert_eq!(*h.bluetooth.borrow(), vec![(true, "headphones".to_string())]);
}

#[test]
fn a_stopped_action_whose_undo_is_unconfirmed_says_what_to_check() {
    let (mut c, mut brain, h) = session(Mode::Background, true);
    c.capture_once().unwrap();
    while !brain.idle() {}
    h.bluetooth_hangs.set(true);
    *h.bluetooth_stop_note.borrow_mut() = Some("check Bluetooth in Settings".into());
    c.set_user_monitor(monitor(vec![vec![], vec![], vec![], vec![esc(1.0), esc(1.2)]]));
    brain.say(
        "computer.commands",
        json!({"cmds": [{"cmd_id": "c1", "line": "bluetooth connect \"headphones\"", "frame_seq": 1, "mode": "background"}]}),
    );
    c.pump(T).unwrap();
    brain.expect("computer.input.nack");
    let r = brain.expect("computer.command.results")["results"]
        .as_array()
        .unwrap()
        .clone();
    assert_eq!(
        r[0]["error"],
        json!("bad_command: stopped by the user; check Bluetooth in Settings")
    );
}

#[test]
fn escape_twice_cancels_an_output_switch_still_running() {
    use freefall_client_core::lines::Volume;
    let (mut c, mut brain, h) = session(Mode::Background, true);
    c.capture_once().unwrap();
    while !brain.idle() {}
    h.output_hangs.set(true);
    c.set_user_monitor(monitor(vec![vec![], vec![], vec![], vec![esc(1.0), esc(1.2)]]));
    brain.say(
        "computer.commands",
        json!({"cmds": [{"cmd_id": "c1", "line": "volume output \"headphones\"", "frame_seq": 1, "mode": "background"}]}),
    );
    c.pump(T).unwrap();
    assert_eq!(
        brain.expect("computer.input.nack"),
        json!({"scope": "escape", "cmd_ids": ["c1"], "released": []})
    );
    let r = brain.expect("computer.command.results")["results"]
        .as_array()
        .unwrap()
        .clone();
    assert!(r[0]["error"].as_str().unwrap().contains("stopped by the user"), "{r:?}");
    assert_eq!(h.output_cancels.get(), 1, "the pending switch is cancelled");
    assert_eq!(*h.volume.borrow(), vec![Volume::Output("headphones".into())]);
}

#[test]
fn a_stop_read_while_an_output_switch_finished_still_cancels_it() {
    let (mut c, mut brain, h) = session(Mode::Background, true);
    c.capture_once().unwrap();
    while !brain.idle() {}
    // The switch is already done when the session first looks, but the
    // shortcut was pressed: Stop wins and the switch is undone.
    c.set_user_monitor(monitor(vec![vec![], vec![esc(1.0), esc(1.2)]]));
    brain.say(
        "computer.commands",
        json!({"cmds": [{"cmd_id": "c1", "line": "volume output \"headphones\"", "frame_seq": 1, "mode": "background"}]}),
    );
    c.pump(T).unwrap();
    assert_eq!(
        brain.expect("computer.input.nack"),
        json!({"scope": "escape", "cmd_ids": ["c1"], "released": []})
    );
    let r = brain.expect("computer.command.results")["results"]
        .as_array()
        .unwrap()
        .clone();
    assert!(r[0]["error"].as_str().unwrap().contains("stopped by the user"), "{r:?}");
    assert_eq!(
        h.output_cancels.get(),
        1,
        "the finished switch is cancelled, not accepted"
    );
}

#[test]
fn a_takeover_cancels_an_output_switch_still_running() {
    // Drive mode: a click NACKs the in-flight command, so the switch must
    // be cancelled too, not left to land after the brain moved on.
    let (mut c, mut brain, h) = drive_session();
    c.set_launcher(Box::new(h.launcher()));
    h.output_hangs.set(true);
    c.set_user_monitor(monitor(vec![vec![], vec![], vec![], vec![CLICK]]));
    brain.say(
        "computer.commands",
        json!({"cmds": [cmd("c1", "volume output \"headphones\"")]}),
    );
    c.pump(T).unwrap();
    assert_eq!(
        brain.expect("computer.input.nack"),
        json!({"scope": "user-input", "cmd_ids": ["c1"], "released": []})
    );
    let r = brain.expect("computer.command.results")["results"]
        .as_array()
        .unwrap()
        .clone();
    assert!(
        r[0]["error"].as_str().unwrap().contains("interrupted by the user"),
        "{r:?}"
    );
    assert_eq!(h.output_cancels.get(), 1, "the pending switch is cancelled");
}

#[test]
fn a_takeover_during_an_output_switch_skips_the_rest_of_the_batch() {
    // The click NACKed c1 and c2 while the switch ran: c2 must not post.
    let (mut c, mut brain, h) = drive_session();
    c.set_launcher(Box::new(h.launcher()));
    h.output_hangs.set(true);
    c.set_user_monitor(monitor(vec![vec![], vec![], vec![], vec![CLICK]]));
    brain.say(
        "computer.commands",
        json!({"cmds": [cmd("c1", "volume output \"headphones\""), cmd("c2", "click 10 10")]}),
    );
    c.pump(T).unwrap();
    assert_eq!(
        brain.expect("computer.input.nack"),
        json!({"scope": "user-input", "cmd_ids": ["c1", "c2"], "released": []})
    );
    let r = brain.expect("computer.command.results")["results"]
        .as_array()
        .unwrap()
        .clone();
    assert_eq!(r.len(), 2, "{r:?}");
    assert!(
        r.iter()
            .all(|r| r["error"].as_str().unwrap().contains("interrupted by the user")),
        "{r:?}"
    );
    assert!(
        h.posted.borrow().is_empty(),
        "nothing posted after the takeover: {:?}",
        h.posted.borrow()
    );
}

#[test]
fn a_takeover_whose_nack_cannot_be_sent_still_skips_the_rest_of_the_batch() {
    // The brain is gone: the NACK fails, but the user took over all the same.
    let (mut c, mut brain, h) = drive_session();
    c.set_launcher(Box::new(h.launcher()));
    h.output_hangs.set(true);
    c.set_user_monitor(monitor(vec![vec![], vec![], vec![], vec![CLICK]]));
    brain.say(
        "computer.commands",
        json!({"cmds": [cmd("c1", "volume output \"headphones\""), cmd("c2", "click 10 10")]}),
    );
    drop(brain);
    assert!(c.pump(T).is_err());
    assert_eq!(h.output_cancels.get(), 1, "the pending switch is cancelled");
    assert!(
        h.posted.borrow().is_empty(),
        "nothing posted after the takeover: {:?}",
        h.posted.borrow()
    );
}

#[test]
fn wifi_is_planned_without_names_in_dry_run_refused_in_guide_and_posts_no_input() {
    use freefall_client_core::lines::Wifi;
    let line = |l: &str, mode: &str| json!([{"cmd_id": "c1", "line": l, "frame_seq": 1, "mode": mode}]);
    let (mut c, mut brain, h) = session(Mode::DryRun, false);
    let r = command(&mut brain, &mut c, line("wifi connect \"Home 5G\"", "dry-run"));
    assert_eq!(r[0]["observed"], json!({"via": "dry-run", "planned": ["wifi connect"]}));
    assert!(h.wifi.borrow().is_empty());
    let (mut c, mut brain, h) = session(Mode::Guide, true);
    let r = command(&mut brain, &mut c, line("wifi off", "guide"));
    assert!(r[0]["error"].as_str().unwrap().contains("guide"), "{r:?}");
    assert!(h.wifi.borrow().is_empty());
    let (mut c, mut brain, h) = session(Mode::Background, true);
    for l in ["wifi off", "wifi connect \"Office\"", "wifi disconnect"] {
        let r = command(&mut brain, &mut c, line(l, "background"));
        assert_eq!(r[0]["observed"], json!({"via": "launcher"}), "{l}");
    }
    assert_eq!(
        *h.wifi.borrow(),
        vec![Wifi::Radio(false), Wifi::Connect("Office".into()), Wifi::Disconnect]
    );
    assert!(h.posted.borrow().is_empty(), "no key or mouse events");
    c.set_launcher(Box::new(freefall_client_core::backend::NoLauncher));
    let r = command(&mut brain, &mut c, line("wifi on", "background"));
    assert!(
        r[0]["error"].as_str().unwrap().contains("cannot control Wi-Fi"),
        "{r:?}"
    );
}

#[test]
fn media_runs_full_screen_only_planned_in_dry_run_and_posts_no_input() {
    use freefall_client_core::lines::Media;
    let line = |l: &str, mode: &str| json!([{"cmd_id": "c1", "line": l, "frame_seq": 1, "mode": mode}]);
    let uri = "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M";
    // Private (bound to FixtureApp): refused before the launcher, in every mode.
    for (mode, name) in [(Mode::DryRun, "dry-run"), (Mode::Background, "background")] {
        let (mut c, mut brain, h) = session(mode, true);
        let r = command(&mut brain, &mut c, line("media play", name));
        assert!(r[0]["error"].as_str().unwrap().contains("full-screen"), "{r:?}");
        assert!(h.media.borrow().is_empty());
    }
    let (mut c, mut brain, h) = session(Mode::DryRun, false);
    let r = command(&mut brain, &mut c, line(&format!("media open \"{uri}\""), "dry-run"));
    assert_eq!(r[0]["observed"], json!({"via": "dry-run", "planned": ["media open"]}));
    assert!(h.media.borrow().is_empty());
    let (mut c, mut brain, h) = drive_session();
    c.set_launcher(Box::new(h.launcher()));
    for l in ["media play", "media next", &format!("media open \"{uri}\"")] {
        let r = command(&mut brain, &mut c, json!([cmd("c1", l)]));
        assert_eq!(r[0]["observed"], json!({"via": "launcher"}), "{l}");
    }
    assert_eq!(
        *h.media.borrow(),
        vec![Media::Play, Media::Next, Media::Open(uri.into())]
    );
    assert!(h.posted.borrow().is_empty(), "no key or mouse events");
    c.set_launcher(Box::new(freefall_client_core::backend::NoLauncher));
    let r = command(&mut brain, &mut c, json!([cmd("c1", "media pause")]));
    assert!(
        r[0]["error"].as_str().unwrap().contains("cannot control music"),
        "{r:?}"
    );
}

#[test]
fn a_stop_during_the_first_tree_walk_sends_no_element_table() {
    use freefall_client_core::safety::{UserEvent, UserEventKind};
    for stop_at in [0, 2] {
        let (mut c, mut brain, h) = session(Mode::DryRun, true);
        h.tree.borrow_mut().push(button("Search", [600, 300, 80, 30], true));
        let mut polls = 0;
        c.set_user_monitor(Box::new(move || {
            polls += 1;
            let esc = |t| UserEvent {
                kind: UserEventKind::KeyDown { escape: true },
                tag: 0,
                t,
            };
            if polls == stop_at {
                vec![esc(0.0), esc(0.1)]
            } else {
                vec![]
            }
        }));
        // Poll 1 follows the grab, poll 2 the tree walk.
        assert!(c.capture_first().unwrap());
        brain.expect("media");
        brain.expect("media.frame.meta");
        if stop_at == 0 {
            brain.expect("ax.elements");
        } else {
            while let Some(m) = brain.0.recv(Duration::from_millis(50)).unwrap() {
                if let Incoming::Text(t) = m {
                    assert!(!t.contains("\"ax.elements\""), "{t}");
                }
            }
        }
    }
}

#[test]
fn full_screen_background_runs_system_actions_but_never_app_input() {
    use freefall_client_core::lines::Volume;
    let (mut c, mut brain, h) = session(Mode::Background, false);
    let cmd =
        |id: &str, l: &str| json!({"cmd_id": id, "line": l, "frame_seq": 1, "mode": "background", "app_only": true});
    let r = command(
        &mut brain,
        &mut c,
        json!([
            cmd("c1", "open \"Calculator\""),
            cmd("c2", "volume 30"),
            cmd("c3", "click 640 360"),
            cmd("c4", "type \"hello\""),
        ]),
    );
    assert_eq!(r[0]["observed"], json!({"via": "launcher"}), "{r:?}");
    assert_eq!(r[1]["observed"], json!({"via": "launcher"}), "{r:?}");
    assert_eq!(r[2]["error"], json!("no_target_app"));
    assert_eq!(r[3]["error"], json!("no_target_app"));
    assert_eq!(*h.opened.borrow(), vec![("Calculator".into(), OpenScope::AppOnly)]);
    assert_eq!(*h.volume.borrow(), vec![Volume::Set(30)]);
    assert!(
        h.posted.borrow().is_empty(),
        "no key or mouse events without a target app"
    );
}

#[test]
fn frames_carry_the_newest_brain_ts_seen_before_the_grab_started() {
    let (mut c, mut brain, _h) = session(Mode::DryRun, false);
    let create_ts = {
        assert!(c.capture_once().unwrap());
        brain.expect("media");
        brain.expect("media.frame.meta").get("after_brain_ts").cloned()
    };
    // The brain hides something, then sends any event past that point.
    let env = json!({"type": "computer.label.updated", "id": "evt_b", "session": "s_1", "ts": 7.5,
                     "data": {"label": "Thinking"}});
    brain.0.send_text(env.to_string()).unwrap();
    // A frame grabbed before the client read that event never claims it.
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    assert_eq!(
        brain.expect("media.frame.meta").get("after_brain_ts").cloned(),
        create_ts
    );
    c.pump(T).unwrap();
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    assert_eq!(brain.expect("media.frame.meta")["after_brain_ts"], json!(7.5));
    // An older ts arriving later never moves the boundary back.
    brain.say("computer.label.updated", json!({"label": "Listening"})); // ts 1.0
    c.pump(T).unwrap();
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    assert_eq!(brain.expect("media.frame.meta")["after_brain_ts"], json!(7.5));
}

#[test]
fn a_buffered_frame_is_stamped_by_when_its_pixels_arrived_not_by_the_grab() {
    let (mut c, mut brain, h) = session(Mode::DryRun, false);
    // A stream buffer that arrived before the brain hid the stage...
    let before = std::time::Instant::now();
    std::thread::sleep(Duration::from_millis(5));
    let env = json!({"type": "computer.label.updated", "id": "evt_b", "session": "s_1", "ts": 9.0,
                     "data": {"label": "Thinking"}});
    brain.0.send_text(env.to_string()).unwrap();
    c.pump(T).unwrap();
    // ...handed out by a grab after the client read the boundary event.
    h.buffered.set(Acquired::At(before));
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    let meta = brain.expect("media.frame.meta");
    assert_ne!(meta.get("after_brain_ts"), Some(&json!(9.0)), "{meta}");
    // A buffer that arrived after the read carries the boundary.
    std::thread::sleep(Duration::from_millis(5));
    h.buffered.set(Acquired::At(std::time::Instant::now()));
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    assert_eq!(brain.expect("media.frame.meta")["after_brain_ts"], json!(9.0));
    // A buffer whose age the source cannot tell proves nothing, however
    // late it was copied or handed out.
    h.buffered.set(Acquired::Unknown);
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    let meta = brain.expect("media.frame.meta");
    assert!(meta.get("after_brain_ts").is_none_or(|v| v.is_null()), "{meta}");
}

#[test]
fn every_session_advertises_acquisition_stamps() {
    let (client_end, brain_end) = mem_pair();
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "freefall/0.2"}));
    let mut c = Client::new(
        ClientConfig::new("freefall-test/0.1"),
        client_end,
        fakes::backends(None).0,
    );
    c.start(Duration::from_secs(1)).unwrap();
    let create = brain.expect("session.create");
    assert!(
        create["capabilities"]
            .as_array()
            .unwrap()
            .contains(&json!("capture.after_ts"))
    );
}

#[test]
fn a_volume_change_reports_the_level_before_and_after_for_undo() {
    use freefall_client_core::backend::VolumeLevel;
    let (mut c, mut brain, h) = session(Mode::Background, false);
    let cmd = |id: &str, l: &str| json!({"cmd_id": id, "line": l, "frame_seq": 1, "mode": "background"});
    h.level.set(Some(VolumeLevel {
        percent: 45,
        muted: false,
    }));
    let r = command(&mut brain, &mut c, json!([cmd("c1", "volume -10")]));
    assert_eq!(r[0]["ok"], json!(true), "{r:?}");
    assert_eq!(r[0]["observed"]["before"], json!({"percent": 45, "muted": false}));
    assert_eq!(r[0]["observed"]["after"], json!({"percent": 35, "muted": false}));
    // Unknown level: the change still runs, with no before/after (no Undo).
    h.level.set(None);
    let r = command(&mut brain, &mut c, json!([cmd("c2", "volume 20")]));
    assert_eq!(r[0]["observed"], json!({"via": "launcher"}), "{r:?}");
}

#[test]
fn esc_twice_while_the_level_is_read_stops_the_volume_change() {
    use freefall_client_core::backend::VolumeLevel;
    let (mut c, mut brain, h) = session(Mode::Background, false);
    h.level.set(Some(VolumeLevel {
        percent: 45,
        muted: false,
    }));
    // Nothing before the command; Esc twice arrives during the level read.
    c.set_user_monitor(monitor(vec![vec![], vec![esc(1.0), esc(1.2)]]));
    let cmd = |id: &str, l: &str| json!({"cmd_id": id, "line": l, "frame_seq": 1, "mode": "background"});
    brain.say("computer.commands", json!({"cmds": [cmd("c1", "volume unmute")]}));
    c.pump(T).unwrap();
    let mut r = None;
    while let Some(m) = brain.0.recv(Duration::from_millis(200)).unwrap() {
        if let Incoming::Text(t) = m {
            let v: Value = serde_json::from_str(&t).unwrap();
            if v["type"] == "computer.command.results" {
                r = Some(v["data"]["results"][0].clone());
            }
        }
    }
    let r = r.expect("results");
    assert_eq!(r["ok"], json!(false), "{r}");
    assert!(
        r["error"]
            .as_str()
            .unwrap()
            .starts_with("bad_command: stopped by the user"),
        "{r}"
    );
    assert!(h.volume.borrow().is_empty(), "the change must not run");
}

#[test]
fn a_standby_session_says_so_runs_only_system_lines_and_answers_no_element_query() {
    use freefall_client_core::backend::VolumeLevel;
    let (client_end, brain_end) = mem_pair();
    let (backends, h) = fakes::backends(None);
    let mut cfg = ClientConfig::new("freefall-linux/0.1");
    cfg.mode = Mode::Background;
    cfg.standby = true;
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "freefall/0.2"}));
    let mut c = Client::new(cfg, client_end, backends);
    c.set_launcher(Box::new(h.launcher()));
    c.start(Duration::from_secs(1)).unwrap();
    let create = brain.expect("session.create");
    assert_eq!(create["standby"], json!(true));
    assert_eq!(create["platform"], json!("linux"));
    assert_eq!(create["mode"], json!("background"));
    h.level.set(Some(VolumeLevel {
        percent: 45,
        muted: false,
    }));
    let cmd = |id: &str, l: &str| json!({"cmd_id": id, "line": l, "frame_seq": 0, "mode": "background"});
    let r = command(
        &mut brain,
        &mut c,
        json!([
            cmd("c1", "volume 30"),
            cmd("c2", "click 10 10"),
            cmd("c3", "type \"hi\"")
        ]),
    );
    assert_eq!(r[0]["ok"], json!(true), "{r:?}");
    assert_eq!(r[0]["observed"]["after"], json!({"percent": 30, "muted": false}));
    for refused in &r[1..] {
        assert_eq!(refused["ok"], json!(false), "{refused}");
        assert!(
            refused["error"].as_str().unwrap().contains("system actions only"),
            "{refused}"
        );
    }
    assert!(h.posted.borrow().is_empty(), "no input events from a standby session");
    brain.say("ax.query", json!({"query_id": "q1"}));
    c.pump(T).unwrap();
    assert!(brain.idle(), "a standby session sends no ax.result");
}

#[test]
fn an_ordinary_session_create_has_no_standby_key() {
    let (client_end, brain_end) = mem_pair();
    let (backends, _h) = fakes::backends(None);
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "freefall/0.2"}));
    let mut c = Client::new(ClientConfig::new("freefall-linux/0.1"), client_end, backends);
    c.start(Duration::from_secs(1)).unwrap();
    assert!(brain.expect("session.create").get("standby").is_none());
}

#[test]
fn only_a_hands_free_request_says_it_was_heard_hands_free() {
    for hands_free in [false, true] {
        let (client_end, brain_end) = mem_pair();
        let (backends, _h) = fakes::backends(None);
        let mut brain = Brain(brain_end);
        brain.say("session.created", json!({"session": "s_1", "brain": "freefall/0.2"}));
        let mut cfg = ClientConfig::new("freefall-linux/0.1");
        cfg.hands_free = hands_free;
        let mut c = Client::new(cfg, client_end, backends);
        c.start(Duration::from_secs(1)).unwrap();
        let create = brain.expect("session.create");
        let said = create["capabilities"]
            .as_array()
            .unwrap()
            .contains(&json!("speech.hands_free"));
        assert_eq!(said, hands_free);
    }
}

#[test]
fn an_exact_line_names_the_device_exactly_and_only_then() {
    let (mut c, mut brain, h) = session(Mode::Background, false);
    let cmd = |id: &str, l: &str, exact: bool| {
        let mut v = json!({"cmd_id": id, "line": l, "frame_seq": 1, "mode": "background"});
        if exact {
            v["exact"] = json!(true);
        }
        v
    };
    let r = command(
        &mut brain,
        &mut c,
        json!([
            cmd("c1", r#"bluetooth disconnect "Studio Pro""#, true),
            cmd("c2", r#"volume output "Ryzen Speaker""#, true),
            cmd("c3", r#"bluetooth connect "headphones""#, false),
        ]),
    );
    assert!(r.iter().all(|x| x["ok"] == json!(true)), "{r:?}");
    // Only the exact lines took the exact path; the user's words did not.
    assert_eq!(
        *h.exact.borrow(),
        vec!["Studio Pro".to_string(), "Ryzen Speaker".to_string()]
    );
    assert_eq!(h.bluetooth.borrow().len(), 2);
}
