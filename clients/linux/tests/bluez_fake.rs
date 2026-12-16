//! `Bluez` against a fake BlueZ (ObjectManager, an adapter and three
//! devices) on a private D-Bus daemon. No real Bluetooth, adapter or system
//! bus is touched. Skipped when `dbus-daemon` is not installed.

#![cfg(target_os = "linux")]

use std::io::{BufRead, BufReader};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use freefall_linux::bluetooth_dbus::{Bluez, UNDO_UNCONFIRMED};

struct FakeDevice {
    alias: String,
    icon: String,
    paired: bool,
    connected: AtomicBool,
    /// Connect takes this long; a Disconnect meanwhile cancels it, as in BlueZ.
    slow: Option<Duration>,
    /// Connect fails at once with org.bluez.Error.InProgress (another
    /// client is connecting it).
    busy: bool,
    /// Disconnect takes this long before the device is disconnected.
    slow_disconnect: Option<Duration>,
    /// As BlueZ once the link is up: Connect connects at once, then is
    /// answered with an error as soon as a Disconnect arrives (before
    /// that Disconnect has torn the link down).
    aborts: bool,
    /// Disconnect is refused with this BlueZ error (after being counted).
    disconnect_error: Option<&'static str>,
    /// The next Disconnect fails with org.bluez.Error.Failed, leaving a
    /// pending Connect to finish (a transient error).
    fails_once: AtomicBool,
    /// Connect answers the bus's NoReply (connecting nothing), but only
    /// once the transient Disconnect error above has been given: the test
    /// decides the order, not the clock.
    no_reply_after_refusal: bool,
    /// Disconnects asked for so far (counted when they arrive).
    asked: AtomicU32,
    disconnects: AtomicU32,
    calls: Arc<Mutex<Vec<String>>>,
}

#[derive(Debug, zbus::DBusError)]
// BlueZ's own errors, and the bus's NoReply (a timeout BlueZ's clients see).
#[zbus(prefix = "org")]
enum BluezError {
    #[zbus(error)]
    ZBus(zbus::Error),
    #[zbus(name = "bluez.Error.InProgress")]
    InProgress(String),
    #[zbus(name = "bluez.Error.Failed")]
    Failed(String),
    #[zbus(name = "bluez.Error.NotConnected")]
    NotConnected(String),
    #[zbus(name = "freedesktop.DBus.Error.NoReply")]
    NoReply(String),
}

#[zbus::interface(name = "org.bluez.Device1")]
impl FakeDevice {
    async fn connect(&self) -> Result<(), BluezError> {
        self.calls.lock().unwrap().push(format!("connect {}", self.alias));
        if self.busy {
            return Err(BluezError::InProgress("In Progress".into()));
        }
        if self.no_reply_after_refusal {
            let until = std::time::Instant::now() + Duration::from_secs(5);
            while self.fails_once.load(Ordering::SeqCst) && std::time::Instant::now() < until {
                async_io::Timer::after(Duration::from_millis(5)).await;
            }
            return Err(BluezError::NoReply("Did not receive a reply".into()));
        }
        if self.aborts {
            self.connected.store(true, Ordering::SeqCst);
            let asked = self.asked.load(Ordering::SeqCst);
            let until = std::time::Instant::now() + self.slow.unwrap_or_default();
            while std::time::Instant::now() < until {
                if self.asked.load(Ordering::SeqCst) != asked {
                    return Err(BluezError::Failed("Operation canceled".into()));
                }
                async_io::Timer::after(Duration::from_millis(5)).await;
            }
            return Ok(());
        }
        let before = self.disconnects.load(Ordering::SeqCst);
        if let Some(slow) = self.slow {
            async_io::Timer::after(slow).await;
        }
        if self.disconnects.load(Ordering::SeqCst) == before {
            self.connected.store(true, Ordering::SeqCst);
        }
        Ok(())
    }
    async fn disconnect(&self) -> Result<(), BluezError> {
        self.calls.lock().unwrap().push(format!("disconnect {}", self.alias));
        self.asked.fetch_add(1, Ordering::SeqCst);
        if self.fails_once.swap(false, Ordering::SeqCst) {
            return Err(BluezError::Failed("Operation failed".into()));
        }
        match self.disconnect_error {
            Some("NoReply") => {
                return Err(BluezError::NoReply("Did not receive a reply".into()));
            }
            Some("NotConnected") => {
                // It dropped by itself before the undo came.
                self.connected.store(false, Ordering::SeqCst);
                return Err(BluezError::NotConnected("Not Connected".into()));
            }
            Some(_) => return Err(BluezError::Failed("Operation failed".into())),
            None => {}
        }
        if let Some(slow) = self.slow_disconnect {
            async_io::Timer::after(slow).await;
        }
        self.disconnects.fetch_add(1, Ordering::SeqCst);
        self.connected.store(false, Ordering::SeqCst);
        Ok(())
    }
    fn pair(&self) {
        self.calls.lock().unwrap().push(format!("pair {}", self.alias));
    }
    #[zbus(property)]
    fn alias(&self) -> String {
        self.alias.clone()
    }
    #[zbus(property)]
    fn name(&self) -> String {
        self.alias.clone()
    }
    #[zbus(property)]
    fn icon(&self) -> String {
        self.icon.clone()
    }
    #[zbus(property)]
    fn paired(&self) -> bool {
        self.paired
    }
    #[zbus(property)]
    fn connected(&self) -> bool {
        self.connected.load(Ordering::SeqCst)
    }
}

/// A phone sharing its connection over Bluetooth (PAN).
struct FakeNetwork;

#[zbus::interface(name = "org.bluez.Network1")]
impl FakeNetwork {
    #[zbus(property)]
    fn connected(&self) -> bool {
        true
    }
    #[zbus(property)]
    fn interface(&self) -> String {
        "bnep0".into()
    }
}

struct FakeAdapter {
    powered: bool,
}

#[zbus::interface(name = "org.bluez.Adapter1")]
impl FakeAdapter {
    #[zbus(property)]
    fn powered(&self) -> bool {
        self.powered
    }
}

struct Daemon(Child);
impl Drop for Daemon {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn private_bus() -> Option<(Daemon, String)> {
    let mut child = Command::new("dbus-daemon")
        .args(["--session", "--nofork", "--print-address=1"])
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .ok()?;
    let mut line = String::new();
    BufReader::new(child.stdout.take()?).read_line(&mut line).ok()?;
    Some((Daemon(child), line.trim().to_string()))
}

fn fake_bluez(address: &str, powered: bool, calls: &Arc<Mutex<Vec<String>>>) -> zbus::blocking::Connection {
    let device = |alias: &str, icon: &str, paired: bool| FakeDevice {
        alias: alias.into(),
        icon: icon.into(),
        paired,
        connected: AtomicBool::new(false),
        slow: None,
        busy: false,
        slow_disconnect: None,
        aborts: false,
        disconnect_error: None,
        fails_once: AtomicBool::new(false),
        no_reply_after_refusal: false,
        asked: AtomicU32::new(0),
        disconnects: AtomicU32::new(0),
        calls: calls.clone(),
    };
    zbus::blocking::connection::Builder::address(address)
        .unwrap()
        .name("org.bluez")
        .unwrap()
        .serve_at("/", zbus::fdo::ObjectManager)
        .unwrap()
        .serve_at("/org/bluez/hci0", FakeAdapter { powered })
        .unwrap()
        .serve_at(
            "/org/bluez/hci0/dev_AA",
            FakeDevice {
                // Disconnecting the headphones takes a moment.
                slow_disconnect: Some(Duration::from_millis(400)),
                ..device("Sony WH-1000XM5", "audio-headphones", true)
            },
        )
        .unwrap()
        .serve_at(
            "/org/bluez/hci0/dev_BB",
            FakeDevice {
                // The keyboard is slow to answer Connect.
                slow: Some(Duration::from_millis(800)),
                ..device("MX Keys", "input-keyboard", true)
            },
        )
        .unwrap()
        .serve_at(
            "/org/bluez/hci0/dev_DD",
            FakeDevice {
                // Another client is already connecting the speaker.
                busy: true,
                ..device("Kitchen Speaker", "audio-speakers", true)
            },
        )
        .unwrap()
        .serve_at(
            "/org/bluez/hci0/dev_EE",
            FakeDevice {
                connected: AtomicBool::new(true),
                ..device("Pixel Phone", "phone", true)
            },
        )
        .unwrap()
        .serve_at("/org/bluez/hci0/dev_EE", FakeNetwork)
        .unwrap()
        .serve_at(
            "/org/bluez/hci0/dev_CC",
            device("Stranger's Buds", "audio-headphones", false),
        )
        .unwrap()
        .serve_at(
            "/org/bluez/hci0/dev_GG",
            FakeDevice {
                // Connects, but will not let go: Disconnect fails.
                disconnect_error: Some("Failed"),
                ..device("Desk Lamp", "", true)
            },
        )
        .unwrap()
        .serve_at(
            "/org/bluez/hci0/dev_HH",
            FakeDevice {
                // BlueZ says it is not connected when asked to disconnect.
                disconnect_error: Some("NotConnected"),
                ..device("Old Mouse", "", true)
            },
        )
        .unwrap()
        .serve_at(
            "/org/bluez/hci0/dev_II",
            FakeDevice {
                // Connects slowly; Stop's cancel meets a transient error,
                // so the Connect lands and must be undone.
                slow: Some(Duration::from_millis(300)),
                fails_once: AtomicBool::new(true),
                ..device("Hall Speaker", "", true)
            },
        )
        .unwrap()
        .serve_at(
            "/org/bluez/hci0/dev_KK",
            FakeDevice {
                fails_once: AtomicBool::new(true),
                no_reply_after_refusal: true,
                ..device("Porch Speaker", "", true)
            },
        )
        .unwrap()
        .serve_at(
            "/org/bluez/hci0/dev_JJ",
            FakeDevice {
                // The bus gives up on Disconnect at once (NoReply); it stays
                // connected for now, but the change may still land.
                connected: AtomicBool::new(true),
                disconnect_error: Some("NoReply"),
                ..device("Desk Radio", "", true)
            },
        )
        .unwrap()
        .serve_at(
            "/org/bluez/hci0/dev_FF",
            FakeDevice {
                // Connected, but another client holds it once it drops:
                // reconnecting is refused.
                connected: AtomicBool::new(true),
                busy: true,
                ..device("Car Kit", "", true)
            },
        )
        .unwrap()
        .build()
        .unwrap()
}

#[test]
fn connects_and_disconnects_only_paired_devices_and_never_pairs() {
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    let bt = Bluez::at(&address).unwrap();

    let (devices, powered) = bt.devices().unwrap();
    assert!(powered);
    assert_eq!(devices.len(), 11);
    assert_eq!(bt.set(true, "my headphones"), Ok("bluez-connect"));
    assert_eq!(bt.set(true, "Sony WH-1000XM5"), Ok("bluez-already-connected"));
    assert_eq!(bt.set(false, "sony"), Ok("bluez-disconnect"));
    assert_eq!(bt.set(false, "keyboard"), Ok("bluez-already-disconnected"));
    let err = bt.set(true, "Stranger's Buds").unwrap_err();
    assert!(err.starts_with("unknown_device"), "{err}");
    assert_eq!(
        *calls.lock().unwrap(),
        ["connect Sony WH-1000XM5", "disconnect Sony WH-1000XM5"],
        "nothing else called, nothing paired"
    );
}

#[test]
fn a_powered_off_adapter_is_reported_not_turned_on() {
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, false, &calls);
    let err = Bluez::at(&address).unwrap().set(true, "headphones").unwrap_err();
    assert!(err.starts_with("bluetooth_off"), "{err}");
    assert!(calls.lock().unwrap().is_empty());
}

#[test]
fn no_bluez_on_the_bus_is_reported() {
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let err = Bluez::at(&address).unwrap().set(true, "headphones").unwrap_err();
    assert!(err.starts_with("bluetooth_unavailable"), "{err}");
}

#[test]
fn a_connect_that_times_out_is_cancelled_so_it_never_lands_late() {
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    let bt = Bluez::at_with_timeout(&address, Duration::from_millis(150)).unwrap();
    let err = bt.set(true, "keyboard").unwrap_err();
    assert!(err.starts_with("bluetooth_failed: Connect"), "{err}");
    // Let the slow Connect finish inside the fake: it must not connect.
    std::thread::sleep(Duration::from_millis(1200));
    let (devices, _) = Bluez::at(&address).unwrap().devices().unwrap();
    let keys = devices.iter().find(|d| d.alias == "MX Keys").unwrap();
    assert!(!keys.connected, "a timed-out Connect still connected");
    assert_eq!(*calls.lock().unwrap(), ["connect MX Keys", "disconnect MX Keys"]);
}

#[test]
fn a_connect_bluez_refuses_is_never_cancelled_it_may_be_someone_elses() {
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    let err = Bluez::at(&address).unwrap().set(true, "speaker").unwrap_err();
    assert!(
        err.starts_with("bluetooth_failed: Connect") && err.contains("InProgress"),
        "{err}"
    );
    assert_eq!(*calls.lock().unwrap(), ["connect Kitchen Speaker"], "no Disconnect");
}

#[test]
fn stop_while_connecting_cancels_the_connect() {
    use freefall_client_core::backend::Pending;
    use freefall_linux::bluetooth_dbus::Running;
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    let mut running = Running::start(Bluez::at(&address).unwrap(), true, "keyboard").unwrap();
    std::thread::sleep(Duration::from_millis(100));
    assert!(running.poll().is_none(), "the slow keyboard is still connecting");
    running.cancel();
    // Let the slow Connect finish inside the fake: it must not connect.
    std::thread::sleep(Duration::from_millis(1000));
    let (devices, _) = Bluez::at(&address).unwrap().devices().unwrap();
    assert!(!devices.iter().find(|d| d.alias == "MX Keys").unwrap().connected);
    // Disconnect at Stop (cancels the pending Connect), and again once
    // Connect has answered.
    assert_eq!(
        *calls.lock().unwrap(),
        ["connect MX Keys", "disconnect MX Keys", "disconnect MX Keys"]
    );
    assert_eq!(running.poll(), Some(Err("bad_command: stopped by the user".into())));
    // Already as asked: done at once, nothing called.
    let mut done = Running::start(Bluez::at(&address).unwrap(), false, "keyboard").unwrap();
    assert_eq!(done.poll(), Some(Ok("bluez-already-disconnected")));
}

#[test]
fn stop_at_once_never_leaves_the_device_connected() {
    use freefall_client_core::backend::Pending;
    use freefall_linux::bluetooth_dbus::Running;
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    for _ in 0..5 {
        let mut running = Running::start(Bluez::at(&address).unwrap(), true, "keyboard").unwrap();
        running.cancel(); // no delay: before or just after the worker dispatches
        let deadline = std::time::Instant::now() + Duration::from_secs(3);
        let outcome = loop {
            if let Some(r) = running.poll() {
                break r;
            }
            assert!(std::time::Instant::now() < deadline, "the worker never ended");
            std::thread::sleep(Duration::from_millis(10));
        };
        assert_eq!(outcome, Err("bad_command: stopped by the user".into()));
        std::thread::sleep(Duration::from_millis(900)); // any slow Connect ends
        let (devices, _) = Bluez::at(&address).unwrap().devices().unwrap();
        assert!(!devices.iter().find(|d| d.alias == "MX Keys").unwrap().connected);
        let calls = std::mem::take(&mut *calls.lock().unwrap());
        // Zero calls if stopped before dispatch; otherwise every Connect is
        // followed by a Disconnect.
        let connects = calls.iter().filter(|c| c.starts_with("connect")).count();
        assert!(connects <= 1, "{calls:?}");
        if connects == 1 {
            assert_eq!(calls.last().unwrap(), "disconnect MX Keys", "{calls:?}");
        }
    }
}

#[test]
fn dropping_a_running_call_stops_it() {
    use freefall_linux::bluetooth_dbus::Running;
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    let running = Running::start(Bluez::at(&address).unwrap(), true, "keyboard").unwrap();
    std::thread::sleep(Duration::from_millis(100));
    drop(running);
    std::thread::sleep(Duration::from_millis(1200));
    let (devices, _) = Bluez::at(&address).unwrap().devices().unwrap();
    assert!(!devices.iter().find(|d| d.alias == "MX Keys").unwrap().connected);
}

#[test]
fn stopping_a_call_bluez_already_refused_disconnects_nothing() {
    use freefall_client_core::backend::Pending;
    use freefall_linux::bluetooth_dbus::Running;
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    // Dropped, or stopped, after BlueZ answered InProgress but before poll.
    let running = Running::start(Bluez::at(&address).unwrap(), true, "speaker").unwrap();
    std::thread::sleep(Duration::from_millis(100));
    drop(running);
    let mut running = Running::start(Bluez::at(&address).unwrap(), true, "speaker").unwrap();
    std::thread::sleep(Duration::from_millis(100));
    running.cancel();
    std::thread::sleep(Duration::from_millis(100));
    assert_eq!(
        *calls.lock().unwrap(),
        ["connect Kitchen Speaker", "connect Kitchen Speaker"],
        "a refused Connect may be another client's: never disconnected"
    );
}

#[test]
fn stop_during_a_disconnect_reconnects_before_cancel_returns() {
    use freefall_client_core::backend::Pending;
    use freefall_linux::bluetooth_dbus::Running;
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    let bt = Bluez::at(&address).unwrap();
    bt.set(true, "sony").unwrap();
    let mut running = Running::start(Bluez::at(&address).unwrap(), false, "sony").unwrap();
    let start = std::time::Instant::now();
    while !calls.lock().unwrap().iter().any(|c| c == "disconnect Sony WH-1000XM5") {
        assert!(start.elapsed() < Duration::from_secs(3), "never disconnected");
        std::thread::sleep(Duration::from_millis(2));
    }
    running.cancel();
    // The client may exit right now: the headphones must be back already.
    assert_eq!(
        *calls.lock().unwrap(),
        [
            "connect Sony WH-1000XM5",
            "disconnect Sony WH-1000XM5",
            "connect Sony WH-1000XM5"
        ]
    );
    let (devices, _) = bt.devices().unwrap();
    assert!(devices.iter().find(|d| d.alias == "Sony WH-1000XM5").unwrap().connected);
    assert_eq!(running.poll(), Some(Err("bad_command: stopped by the user".into())));
}

#[test]
fn a_phone_sharing_its_connection_is_not_disconnected() {
    // Stop could not bring the tether back (Connect restores only
    // auto-connectable profiles), so the disconnect is refused up front.
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    let err = Bluez::at(&address).unwrap().set(false, "pixel phone").unwrap_err();
    assert!(err.contains("sharing a network connection"), "{err}");
    assert!(calls.lock().unwrap().is_empty());
}

#[test]
fn a_network_this_computer_shares_over_bluetooth_blocks_disconnects() {
    // A device using this computer's connection (BlueZ's network server)
    // has no Network1 session: only a bnep interface shows it, and not for
    // which device. Disconnecting could drop it for good.
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    assert_eq!(Bluez::at(&address).unwrap().set(true, "sony"), Ok("bluez-connect"));
    let net = std::env::temp_dir().join(format!("ff-bnep-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&net);
    // bnep0 is the phone's own shared network (outgoing): not ours to keep.
    std::fs::create_dir_all(net.join("bnep0")).unwrap();
    std::fs::create_dir_all(net.join("wlp1s0")).unwrap();
    std::fs::create_dir_all(net.join("bnep1")).unwrap();
    let err = Bluez::at(&address)
        .unwrap()
        .with_net_dir(&net)
        .set(false, "sony")
        .unwrap_err();
    assert!(
        err.contains("this computer is sharing its network over Bluetooth"),
        "{err}"
    );
    let missing = Bluez::at(&address)
        .unwrap()
        .with_net_dir(net.join("missing"))
        .set(false, "sony")
        .unwrap_err();
    assert!(missing.contains("could not check"), "{missing}");
    assert_eq!(*calls.lock().unwrap(), ["connect Sony WH-1000XM5"]);
    std::fs::remove_dir_all(net.join("bnep1")).unwrap();
    let bt = Bluez::at(&address).unwrap().with_net_dir(&net);
    assert_eq!(bt.set(false, "sony"), Ok("bluez-disconnect"));
    let _ = std::fs::remove_dir_all(&net);
}

#[test]
fn the_sharing_check_runs_off_the_session_thread() {
    // Running::start returns before the second BlueZ read, so the session
    // keeps reading Stop; the refusal arrives through poll, nothing sent.
    use freefall_client_core::backend::Pending;
    use freefall_linux::bluetooth_dbus::Running;
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    assert_eq!(Bluez::at(&address).unwrap().set(true, "sony"), Ok("bluez-connect"));
    let net = std::env::temp_dir().join(format!("ff-bnep-worker-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&net);
    std::fs::create_dir_all(net.join("bnep1")).unwrap();
    let bt = Bluez::at(&address).unwrap().with_net_dir(&net);
    let mut running = Running::start(bt, false, "sony").unwrap();
    let start = std::time::Instant::now();
    let r = loop {
        if let Some(r) = running.poll() {
            break r;
        }
        assert!(start.elapsed() < Duration::from_secs(3), "never answered");
        std::thread::sleep(Duration::from_millis(2));
    };
    assert!(r.unwrap_err().contains("sharing its network over Bluetooth"));
    assert_eq!(*calls.lock().unwrap(), ["connect Sony WH-1000XM5"]);
    let _ = std::fs::remove_dir_all(&net);
}

#[test]
fn a_call_that_could_not_answer_in_time_is_never_sent() {
    // Slow reads before the call leave it no time to answer before the
    // brain gives up: refuse with nothing sent, rather than disconnect late.
    use freefall_client_core::backend::Pending;
    use freefall_linux::bluetooth_dbus::Running;
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    assert_eq!(Bluez::at(&address).unwrap().set(true, "sony"), Ok("bluez-connect"));
    let late = || Bluez::at(&address).unwrap().with_budget(Duration::ZERO);
    // No time at all: refused before even reading BlueZ.
    assert!(late().set(false, "sony").unwrap_err().contains("too slowly"));
    let err = Running::start(late(), false, "sony").err().unwrap();
    assert!(err.contains("too slowly"), "{err}");
    // Just enough for the reads, not for the call: refused after them.
    let mut running = Running::start(
        Bluez::at(&address).unwrap().with_budget(Duration::from_secs(4)),
        false,
        "sony",
    )
    .unwrap();
    let start = std::time::Instant::now();
    let r = loop {
        if let Some(r) = running.poll() {
            break r;
        }
        assert!(start.elapsed() < Duration::from_secs(3), "never answered");
        std::thread::sleep(Duration::from_millis(2));
    };
    assert!(r.unwrap_err().contains("too slowly"));
    assert_eq!(*calls.lock().unwrap(), ["connect Sony WH-1000XM5"]);
}

/// A BlueZ whose object list takes `delay` to answer, with one connected
/// pair of headphones and no device methods at all.
struct SlowObjects {
    delay: Duration,
    /// Whether the headphones show as connected.
    connected: bool,
}

type Objects = std::collections::HashMap<
    zbus::zvariant::OwnedObjectPath,
    std::collections::HashMap<String, std::collections::HashMap<String, zbus::zvariant::OwnedValue>>,
>;

#[zbus::interface(name = "org.freedesktop.DBus.ObjectManager")]
impl SlowObjects {
    async fn get_managed_objects(&self) -> Objects {
        use zbus::zvariant::{OwnedObjectPath, OwnedValue, Str};
        async_io::Timer::after(self.delay).await;
        let s = |v: &str| OwnedValue::from(Str::from(v.to_string()));
        let device = [
            ("Alias".to_string(), s("Sony WH-1000XM5")),
            ("Name".to_string(), s("Sony WH-1000XM5")),
            ("Icon".to_string(), s("audio-headphones")),
            ("Paired".to_string(), OwnedValue::from(true)),
            ("Connected".to_string(), OwnedValue::from(self.connected)),
        ];
        let adapter = [("Powered".to_string(), OwnedValue::from(true))];
        [
            (
                OwnedObjectPath::try_from("/org/bluez/hci0").unwrap(),
                [("org.bluez.Adapter1".to_string(), adapter.into())].into(),
            ),
            (
                OwnedObjectPath::try_from("/org/bluez/hci0/dev_AA").unwrap(),
                [("org.bluez.Device1".to_string(), device.into())].into(),
            ),
        ]
        .into()
    }
}

#[test]
fn slow_reads_before_a_disconnect_end_by_the_deadline() {
    // Each read of BlueZ's objects takes 250 ms. The lookup and the sharing
    // check before a Disconnect are both cut to the 300 ms budget, so the
    // answer comes by then and nothing is sent.
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let _bluez = zbus::blocking::connection::Builder::address(address.as_str())
        .unwrap()
        .name("org.bluez")
        .unwrap()
        .serve_at(
            "/",
            SlowObjects {
                delay: Duration::from_millis(250),
                connected: true,
            },
        )
        .unwrap()
        .build()
        .unwrap();
    let bt = Bluez::at(&address).unwrap().with_budget(Duration::from_millis(300));
    let start = std::time::Instant::now();
    let err = bt.set(false, "sony").unwrap_err();
    let took = start.elapsed();
    assert!(!err.contains("Disconnect"), "nothing may be sent: {err}");
    assert!(took < Duration::from_millis(300 + 150), "took {took:?}");
}

#[test]
fn a_disconnect_that_times_out_is_reconnected_when_it_lands_late() {
    // BlueZ tears profiles down before answering: a Disconnect we gave up on
    // must not leave the headphones off after we reported failure.
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    assert_eq!(Bluez::at(&address).unwrap().set(true, "sony"), Ok("bluez-connect"));
    let bt = Bluez::at_with_timeout(&address, Duration::from_millis(150)).unwrap();
    let err = bt.set(false, "sony").unwrap_err();
    assert!(err.starts_with("bluetooth_failed: Disconnect"), "{err}");
    std::thread::sleep(Duration::from_millis(300));
    let (devices, _) = Bluez::at(&address).unwrap().devices().unwrap();
    assert!(devices.iter().find(|d| d.alias == "Sony WH-1000XM5").unwrap().connected);
    assert_eq!(
        *calls.lock().unwrap(),
        [
            "connect Sony WH-1000XM5",
            "disconnect Sony WH-1000XM5",
            "connect Sony WH-1000XM5"
        ]
    );
}

#[test]
fn a_disconnect_that_times_out_ends_by_the_deadline() {
    // The call, the watch for a late Disconnect and the reconnect share one
    // deadline: the answer always comes in time for the brain's wait, even
    // when the Disconnect lands only after the watch has ended.
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    assert_eq!(Bluez::at(&address).unwrap().set(true, "sony"), Ok("bluez-connect"));
    // Calls give up after 150 ms; the Disconnect lands at 400 ms, after
    // the 350 ms budget.
    let bt = Bluez::at_with_timeout(&address, Duration::from_millis(150))
        .unwrap()
        .with_budget(Duration::from_millis(350));
    let start = std::time::Instant::now();
    let err = bt.set(false, "sony").unwrap_err();
    let took = start.elapsed();
    assert!(err.starts_with("bluetooth_failed: Disconnect"), "{err}");
    assert!(took < Duration::from_millis(350 + 150), "took {took:?}");
}

#[test]
fn a_disconnect_without_time_for_its_whole_wait_and_recovery_is_never_sent() {
    // BlueZ may finish a Disconnect as late as the bus lets the call wait,
    // and the watch that undoes a late one must still be running then. Two
    // slow reads leave 7.2 s of the 8 s budget: less than the 4 s call plus
    // the 4 s reserve, so the Disconnect is refused with nothing sent.
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = zbus::blocking::connection::Builder::address(address.as_str())
        .unwrap()
        .name("org.bluez")
        .unwrap()
        .serve_at(
            "/",
            SlowObjects {
                delay: Duration::from_millis(400),
                connected: true,
            },
        )
        .unwrap()
        .serve_at(
            "/org/bluez/hci0/dev_AA",
            one_device(&calls, None, Some(Duration::from_millis(3500))),
        )
        .unwrap()
        .build()
        .unwrap();
    let bt = Bluez::at_with_timeout(&address, Duration::from_secs(4))
        .unwrap()
        .with_budget(Duration::from_secs(8));
    let err = bt.set(false, "sony").unwrap_err();
    assert!(err.contains("too slowly"), "{err}");
    let got = calls.lock().unwrap().clone();
    assert!(got.is_empty(), "{got:?}");
}

#[test]
fn a_timed_out_connect_is_cancelled_before_the_failure_is_reported() {
    // The cancelling Disconnect is waited for, so a retry cannot find the
    // device connected and then lose it to the cancel.
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = zbus::blocking::connection::Builder::address(address.as_str())
        .unwrap()
        .name("org.bluez")
        .unwrap()
        .serve_at("/", zbus::fdo::ObjectManager)
        .unwrap()
        .serve_at("/org/bluez/hci0", FakeAdapter { powered: true })
        .unwrap()
        .serve_at(
            "/org/bluez/hci0/dev_AA",
            one_device(
                &calls,
                Some(Duration::from_millis(800)),
                Some(Duration::from_millis(100)),
            ),
        )
        .unwrap()
        .build()
        .unwrap();
    let bt = Bluez::at_with_timeout(&address, Duration::from_millis(150)).unwrap();
    let start = std::time::Instant::now();
    let err = bt.set(true, "sony").unwrap_err();
    let took = start.elapsed();
    assert!(err.starts_with("bluetooth_failed: Connect"), "{err}");
    // 150 ms for the Connect, then the 100 ms Disconnect, answered.
    assert!(
        took >= Duration::from_millis(240),
        "returned before the cancel finished: {took:?}"
    );
    assert_eq!(
        *calls.lock().unwrap(),
        ["connect Sony WH-1000XM5", "disconnect Sony WH-1000XM5"]
    );
}

/// Headphones on their own, connected unless `slow` (a slow Connect) is set.
fn one_device(
    calls: &Arc<Mutex<Vec<String>>>,
    slow: Option<Duration>,
    slow_disconnect: Option<Duration>,
) -> FakeDevice {
    FakeDevice {
        alias: "Sony WH-1000XM5".into(),
        icon: "audio-headphones".into(),
        paired: true,
        connected: AtomicBool::new(slow.is_none()),
        slow,
        busy: false,
        slow_disconnect,
        aborts: false,
        disconnect_error: None,
        fails_once: AtomicBool::new(false),
        no_reply_after_refusal: false,
        asked: AtomicU32::new(0),
        disconnects: AtomicU32::new(0),
        calls: calls.clone(),
    }
}

#[test]
fn a_connect_without_time_for_its_whole_wait_is_never_sent() {
    // A shorter wait than the bus's could miss a late refusal (another
    // client's attempt in progress) and cancel that client's connection.
    // Two slow reads leave 7.2 s of the 8 s budget, less than the 4 s call
    // plus the 4 s reserve: refused, nothing sent.
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = zbus::blocking::connection::Builder::address(address.as_str())
        .unwrap()
        .name("org.bluez")
        .unwrap()
        .serve_at(
            "/",
            SlowObjects {
                delay: Duration::from_millis(400),
                connected: false,
            },
        )
        .unwrap()
        .serve_at(
            "/org/bluez/hci0/dev_AA",
            one_device(&calls, Some(Duration::from_millis(3500)), None),
        )
        .unwrap()
        .build()
        .unwrap();
    let bt = Bluez::at_with_timeout(&address, Duration::from_secs(4))
        .unwrap()
        .with_budget(Duration::from_secs(8));
    let err = bt.set(true, "sony").unwrap_err();
    assert!(err.contains("too slowly"), "{err}");
    let got = calls.lock().unwrap().clone();
    assert!(got.is_empty(), "{got:?}");
}

#[test]
fn stop_just_before_a_call_that_runs_out_of_time_sends_nothing() {
    use freefall_client_core::backend::Pending;
    use freefall_linux::bluetooth_dbus::Running;
    // The worker holds the Stop lock from its last time check to the send.
    // Here it pauses there until the call no longer fits: it is refused,
    // and the Stop that came meanwhile must not cancel a call never sent
    // (the Disconnect could end another client's connection).
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    // A 1 s call and 1 s reserve fit the 2.3 s budget at first; after the
    // 500 ms pause only 1.8 s are left.
    let bt = Bluez::at_with_timeout(&address, Duration::from_secs(1))
        .unwrap()
        .with_budget(Duration::from_millis(2300))
        .with_pause_before_send(Duration::from_millis(500));
    let mut running = Running::start(bt, true, "sony").unwrap();
    std::thread::sleep(Duration::from_millis(150));
    running.cancel();
    std::thread::sleep(Duration::from_millis(300)); // anything sent lands
    let got = calls.lock().unwrap().clone();
    assert!(got.is_empty(), "{got:?}");
}

/// Headphones whose Disconnect is never answered.
struct Silent;

#[zbus::interface(name = "org.bluez.Device1")]
impl Silent {
    async fn disconnect(&self) {
        std::future::pending::<()>().await;
    }
}

#[test]
fn a_call_bluez_never_answers_leaves_nothing_running_after_the_deadline() {
    // The listener for the answer ends by the deadline, letting go of the
    // connection: nothing stays connected to the bus once the request and
    // its watch are over.
    use zbus::blocking::fdo::DBusProxy;
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let _bluez = zbus::blocking::connection::Builder::address(address.as_str())
        .unwrap()
        .name("org.bluez")
        .unwrap()
        .serve_at(
            "/",
            SlowObjects {
                delay: Duration::ZERO,
                connected: true,
            },
        )
        .unwrap()
        .serve_at("/org/bluez/hci0/dev_AA", Silent)
        .unwrap()
        .build()
        .unwrap();
    let watcher = zbus::blocking::connection::Builder::address(address.as_str())
        .unwrap()
        .build()
        .unwrap();
    let bus = DBusProxy::new(&watcher).unwrap();
    let clients = || bus.list_names().unwrap().iter().filter(|n| n.starts_with(':')).count();
    let before = clients();
    let bt = Bluez::at_with_timeout(&address, Duration::from_millis(300))
        .unwrap()
        .with_budget(Duration::from_millis(800));
    let err = bt.set(false, "sony").unwrap_err();
    assert!(err.starts_with("bluetooth_failed: Disconnect"), "{err}");
    drop(bt);
    std::thread::sleep(Duration::from_millis(300));
    assert_eq!(clients(), before, "a listener kept the connection open");
}

#[test]
fn stop_while_connecting_returns_only_once_the_cancel_has_finished() {
    // BlueZ answers the Connect it cancels before the link is torn down:
    // Stop waits for its Disconnect's own answer, so a retry cannot find
    // the device connected and then lose it to this cancel.
    use freefall_client_core::backend::Pending;
    use freefall_linux::bluetooth_dbus::Running;
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = zbus::blocking::connection::Builder::address(address.as_str())
        .unwrap()
        .name("org.bluez")
        .unwrap()
        .serve_at("/", zbus::fdo::ObjectManager)
        .unwrap()
        .serve_at("/org/bluez/hci0", FakeAdapter { powered: true })
        .unwrap()
        .serve_at(
            "/org/bluez/hci0/dev_AA",
            FakeDevice {
                aborts: true,
                connected: AtomicBool::new(false),
                ..one_device(&calls, Some(Duration::from_secs(3)), Some(Duration::from_millis(500)))
            },
        )
        .unwrap()
        .build()
        .unwrap();
    let mut running = Running::start(Bluez::at(&address).unwrap(), true, "sony").unwrap();
    std::thread::sleep(Duration::from_millis(150));
    running.cancel();
    let (devices, _) = Bluez::at(&address).unwrap().devices().unwrap();
    assert!(!devices[0].connected, "Stop returned with the cancel still running");
    assert_eq!(
        *calls.lock().unwrap(),
        ["connect Sony WH-1000XM5", "disconnect Sony WH-1000XM5"]
    );
}

#[test]
fn a_bus_that_stops_taking_writes_holds_stop_only_until_the_deadline() {
    use freefall_client_core::backend::Pending;
    use freefall_linux::bluetooth_dbus::Running;
    // Every write to the bus stalls far past the deadline. The worker
    // gives up waiting for its write (it counts as sent), so Stop gets the
    // lock at once and everything returns by the deadline, not the stall.
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    let bt = Bluez::at_with_timeout(&address, Duration::from_secs(1))
        .unwrap()
        .with_budget(Duration::from_millis(2500))
        .with_write_stall(Duration::from_secs(60));
    let start = std::time::Instant::now();
    let mut running = Running::start(bt, true, "sony").unwrap();
    std::thread::sleep(Duration::from_millis(300));
    // The Connect was never written (abandoned, nothing changed): there
    // is nothing to undo, and nothing to warn about.
    assert_eq!(running.cancel(), None);
    assert!(start.elapsed() < Duration::from_secs(5), "{:?}", start.elapsed());
}

#[test]
fn a_stop_whose_reconnect_is_refused_says_so() {
    use freefall_client_core::backend::Pending;
    use freefall_linux::bluetooth_dbus::Running;
    // Disconnect succeeded but the session never took the result; Stop
    // reconnects. Refused (another client holds it): Stop says to check.
    // The headphones' undo goes through: no note.
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    let answered = |running: &mut Running| {
        let start = std::time::Instant::now();
        while calls.lock().unwrap().is_empty() {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(5));
        }
        std::thread::sleep(Duration::from_millis(700)); // answered by now
        running.cancel()
    };
    let mut running = Running::start(Bluez::at(&address).unwrap(), false, "car kit").unwrap();
    assert_eq!(answered(&mut running).as_deref(), Some(UNDO_UNCONFIRMED));
    let got = calls.lock().unwrap().clone();
    assert_eq!(got, ["disconnect Car Kit", "connect Car Kit"], "{got:?}");
    // Connected, but the undo's Disconnect is refused: not confirmed.
    calls.lock().unwrap().clear();
    let mut running = Running::start(Bluez::at(&address).unwrap(), true, "desk lamp").unwrap();
    assert_eq!(answered(&mut running).as_deref(), Some(UNDO_UNCONFIRMED));
    // BlueZ answers NotConnected: it is disconnected, as the undo wants.
    calls.lock().unwrap().clear();
    let mut running = Running::start(Bluez::at(&address).unwrap(), true, "old mouse").unwrap();
    assert_eq!(answered(&mut running), None);
    let (devices, _) = Bluez::at(&address).unwrap().devices().unwrap();
    assert!(devices.iter().any(|d| d.alias == "Old Mouse" && !d.connected));
    calls.lock().unwrap().clear();
    let mut running = Running::start(Bluez::at(&address).unwrap(), true, "sony").unwrap();
    assert_eq!(answered(&mut running), None);
    let got = calls.lock().unwrap().clone();
    assert_eq!(
        got,
        ["connect Sony WH-1000XM5", "disconnect Sony WH-1000XM5"],
        "{got:?}"
    );
}

#[test]
fn a_stalled_write_fails_in_half_a_second_and_never_lands() {
    // The caller (the worker, holding the Stop lock) gets an error after
    // 500 ms even with 10 s left. The write is dropped with the
    // connection: BlueZ never gets it, even once the stall ends. One whose
    // time is already up is not even tried.
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    let path = "/org/bluez/hci0/dev_AA";
    let bt = Bluez::at(&address).unwrap().with_write_stall(Duration::from_secs(2));
    let start = std::time::Instant::now();
    let err = bt
        .dispatch_for_test(path, "Connect", start + Duration::from_secs(10))
        .unwrap_err();
    assert!(err.contains("nothing was changed"), "{err}");
    let held = start.elapsed();
    assert!(
        held >= Duration::from_millis(450) && held < Duration::from_millis(900),
        "{held:?}"
    );
    let bt = Bluez::at(&address).unwrap();
    let err = bt
        .dispatch_for_test(path, "Connect", std::time::Instant::now())
        .unwrap_err();
    assert!(err.contains("nothing was changed"), "{err}");
    // The no-reply send of a recovery with no time left: the same bound.
    let bt = Bluez::at(&address).unwrap().with_write_stall(Duration::from_secs(2));
    let start = std::time::Instant::now();
    bt.send_for_test(path, "Connect");
    assert!(start.elapsed() < Duration::from_millis(900), "{:?}", start.elapsed());
    std::thread::sleep(Duration::from_millis(2500));
    let got = calls.lock().unwrap().clone();
    assert!(got.is_empty(), "{got:?}");
}

#[test]
fn stop_before_a_late_disconnect_warns() {
    // The watch saw it connected all along, but the Disconnect was never
    // answered and lands after Stop: Stop must not claim it was undone.
    use freefall_client_core::backend::Pending;
    use freefall_linux::bluetooth_dbus::Running;
    let Some((_daemon, address)) = private_bus() else {
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    assert_eq!(Bluez::at(&address).unwrap().set(true, "sony"), Ok("bluez-connect"));
    let bt = Bluez::at_with_timeout(&address, Duration::from_millis(120))
        .unwrap()
        .with_budget(Duration::from_millis(340));
    let mut running = Running::start(bt, false, "sony").unwrap();
    let until = std::time::Instant::now() + Duration::from_secs(1);
    while calls.lock().unwrap().len() < 2 {
        assert!(std::time::Instant::now() < until);
        std::thread::sleep(Duration::from_millis(5));
    }
    let note = running.cancel();
    std::thread::sleep(Duration::from_millis(300));
    let (devices, _) = Bluez::at(&address).unwrap().devices().unwrap();
    assert!(devices.iter().any(|d| d.alias.starts_with("Sony") && !d.connected));
    assert_eq!(note.as_deref(), Some(UNDO_UNCONFIRMED));
}

#[test]
fn a_cancel_that_fails_once_is_forgiven_when_the_undo_lands() {
    // Stop's cancel gets a transient error, so the Connect lands; the
    // worker then disconnects it and BlueZ confirms: no note.
    use freefall_client_core::backend::Pending;
    use freefall_linux::bluetooth_dbus::Running;
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    let mut running = Running::start(Bluez::at(&address).unwrap(), true, "hall speaker").unwrap();
    let until = std::time::Instant::now() + Duration::from_secs(2);
    while calls.lock().unwrap().is_empty() {
        assert!(std::time::Instant::now() < until);
        std::thread::sleep(Duration::from_millis(5));
    }
    assert_eq!(running.cancel(), None);
    let got = calls.lock().unwrap().clone();
    assert_eq!(
        got,
        [
            "connect Hall Speaker",
            "disconnect Hall Speaker",
            "disconnect Hall Speaker"
        ],
        "{got:?}"
    );
    let (devices, _) = Bluez::at(&address).unwrap().devices().unwrap();
    assert!(devices.iter().any(|d| d.alias == "Hall Speaker" && !d.connected));
}

#[test]
fn stop_after_a_disconnect_the_bus_timed_out_warns() {
    // The bus answers NoReply within the first wait: as uncertain as our
    // own timeout. A connected read cannot rule out a late landing.
    use freefall_client_core::backend::Pending;
    use freefall_linux::bluetooth_dbus::Running;
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    let bt = Bluez::at_with_timeout(&address, Duration::from_millis(120))
        .unwrap()
        .with_budget(Duration::from_millis(340));
    let mut running = Running::start(bt, false, "desk radio").unwrap();
    let until = std::time::Instant::now() + Duration::from_secs(2);
    while calls.lock().unwrap().is_empty() {
        assert!(std::time::Instant::now() < until);
        std::thread::sleep(Duration::from_millis(5));
    }
    assert_eq!(running.cancel().as_deref(), Some(UNDO_UNCONFIRMED));
    let (devices, _) = Bluez::at(&address).unwrap().devices().unwrap();
    assert!(devices.iter().any(|d| d.alias == "Desk Radio" && d.connected));
}

#[test]
fn a_cancel_that_fails_once_is_forgiven_when_the_timeout_cleanup_lands() {
    // Stop's cancel gets a transient error and the Connect then goes
    // unanswered; the worker's own cancel is confirmed: no note.
    use freefall_client_core::backend::Pending;
    use freefall_linux::bluetooth_dbus::Running;
    let Some((_daemon, address)) = private_bus() else {
        eprintln!("skipped: dbus-daemon not installed");
        return;
    };
    let calls = Arc::new(Mutex::new(Vec::new()));
    let _bluez = fake_bluez(&address, true, &calls);
    // Connect stays unanswered until Stop's cancel has been refused, then
    // the bus gives up on it (NoReply): the worker cancels it again.
    let bt = Bluez::at_with_timeout(&address, Duration::from_secs(2))
        .unwrap()
        .with_budget(Duration::from_secs(8));
    let mut running = Running::start(bt, true, "porch speaker").unwrap();
    let until = std::time::Instant::now() + Duration::from_secs(2);
    while calls.lock().unwrap().is_empty() {
        assert!(std::time::Instant::now() < until);
        std::thread::sleep(Duration::from_millis(5));
    }
    assert_eq!(running.cancel(), None);
    let got = calls.lock().unwrap().clone();
    assert_eq!(
        got,
        [
            "connect Porch Speaker",
            "disconnect Porch Speaker",
            "disconnect Porch Speaker"
        ],
        "{got:?}"
    );
    let (devices, _) = Bluez::at(&address).unwrap().devices().unwrap();
    assert!(devices.iter().any(|d| d.alias == "Porch Speaker" && !d.connected));
}
