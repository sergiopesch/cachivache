//! `Bluez` against a fake BlueZ (ObjectManager, an adapter and three
//! devices) on a private D-Bus daemon. No real Bluetooth, adapter or system
//! bus is touched. Skipped when `dbus-daemon` is not installed.

#![cfg(target_os = "linux")]

use std::io::{BufRead, BufReader};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};

use freefall_linux::bluetooth_dbus::Bluez;

struct FakeDevice {
    alias: String,
    icon: String,
    paired: bool,
    connected: bool,
    calls: Arc<Mutex<Vec<String>>>,
}

#[zbus::interface(name = "org.bluez.Device1")]
impl FakeDevice {
    fn connect(&mut self) {
        self.calls.lock().unwrap().push(format!("connect {}", self.alias));
        self.connected = true;
    }
    fn disconnect(&mut self) {
        self.calls.lock().unwrap().push(format!("disconnect {}", self.alias));
        self.connected = false;
    }
    fn pair(&mut self) {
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
        self.connected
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
        connected: false,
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
            device("Sony WH-1000XM5", "audio-headphones", true),
        )
        .unwrap()
        .serve_at("/org/bluez/hci0/dev_BB", device("MX Keys", "input-keyboard", true))
        .unwrap()
        .serve_at(
            "/org/bluez/hci0/dev_CC",
            device("Stranger's Buds", "audio-headphones", false),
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
    assert_eq!(devices.len(), 3);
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
