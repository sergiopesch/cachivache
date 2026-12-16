//! Bluetooth over BlueZ's D-Bus API (`org.bluez` on the system bus):
//! list devices, then `Device1.Connect` or `Device1.Disconnect` on the one
//! `bluetooth::pick` chose. Never pairs, trusts or powers the adapter on.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, mpsc};
use std::time::Duration;

use zbus::blocking::Connection;
use zbus::zvariant::{OwnedObjectPath, OwnedValue};

use freefall_client_core::backend::Pending;

use crate::bluetooth::{self, Device};

/// Connecting can take a few seconds (the device must answer); longer is a
/// failure the user hears about, not a hang.
const CALL_TIMEOUT: Duration = Duration::from_secs(15);

type Managed = HashMap<OwnedObjectPath, HashMap<String, HashMap<String, OwnedValue>>>;

fn e(err: impl std::fmt::Display) -> String {
    format!("bluetooth_failed: {err}")
}

/// No answer in time: ours (`method_timeout`) or the bus daemon's.
fn timed_out(err: &zbus::Error) -> bool {
    match err {
        zbus::Error::InputOutput(io) => io.kind() == std::io::ErrorKind::TimedOut,
        zbus::Error::MethodError(name, _, _) => {
            matches!(
                name.as_str(),
                "org.freedesktop.DBus.Error.NoReply" | "org.freedesktop.DBus.Error.TimedOut"
            )
        }
        _ => false,
    }
}

pub struct Bluez {
    conn: Connection,
    /// The kernel's network interfaces (`/sys/class/net`), where a
    /// Bluetooth network session shows up as `bnepN`. None on a private
    /// bus (tests): the host's interfaces are not that fake BlueZ's.
    net_dir: Option<std::path::PathBuf>,
    /// The latest moment after the request (see [`SEND_BY`]) at which the
    /// Connect or Disconnect may still be sent.
    send_by: Duration,
}

/// The brain waits 30 s for the answer. The reads before the call (the
/// lookup and the sharing check) can each take up to `CALL_TIMEOUT`, and
/// the call itself as long again: send it only while it can still answer
/// in time (2 s spare), otherwise refuse with nothing changed, rather than
/// let a late Disconnect land after the brain reported no answer.
const SEND_BY: Duration = Duration::from_secs(30 - 15 - 2);

const NET_DIR: &str = "/sys/class/net";

impl Bluez {
    /// The system bus, where BlueZ lives.
    pub fn system() -> Result<Bluez, String> {
        let conn = zbus::blocking::connection::Builder::system()
            .map_err(e)?
            .method_timeout(CALL_TIMEOUT)
            .build()
            .map_err(e)?;
        Ok(Bluez {
            conn,
            net_dir: Some(NET_DIR.into()),
            send_by: SEND_BY,
        })
    }

    /// A bus at `address` (tests run a fake BlueZ on a private bus).
    pub fn at(address: &str) -> Result<Bluez, String> {
        Bluez::at_with_timeout(address, CALL_TIMEOUT)
    }

    /// As `at`, with a shorter call timeout (tests).
    pub fn at_with_timeout(address: &str, timeout: Duration) -> Result<Bluez, String> {
        let conn = zbus::blocking::connection::Builder::address(address)
            .map_err(e)?
            .method_timeout(timeout)
            .build()
            .map_err(e)?;
        Ok(Bluez {
            conn,
            net_dir: None,
            send_by: SEND_BY,
        })
    }

    fn managed(&self) -> Result<Managed, String> {
        let reply = self
            .conn
            .call_method(
                Some("org.bluez"),
                "/",
                Some("org.freedesktop.DBus.ObjectManager"),
                "GetManagedObjects",
                &(),
            )
            .map_err(|err| match err {
                zbus::Error::MethodError(name, _, _)
                    if name.as_str() == "org.freedesktop.DBus.Error.ServiceUnknown" =>
                {
                    "bluetooth_unavailable: BlueZ is not running".to_string()
                }
                other => e(other),
            })?;
        reply.body().deserialize().map_err(e)
    }

    /// Send the call only this soon after the request (tests).
    pub fn with_send_by(mut self, send_by: Duration) -> Bluez {
        self.send_by = send_by;
        self
    }

    /// Refuse when the reads so far leave the call no time to answer.
    fn in_time(&self, started: std::time::Instant) -> Result<(), String> {
        if started.elapsed() > self.send_by {
            return Err(
                "bluetooth_failed: Bluetooth is answering too slowly to finish in time; nothing was changed".into(),
            );
        }
        Ok(())
    }

    /// Read network interfaces from `dir` instead of `/sys/class/net` (tests).
    pub fn with_net_dir(mut self, dir: impl Into<std::path::PathBuf>) -> Bluez {
        self.net_dir = Some(dir.into());
        self
    }

    /// Why disconnecting the device at `path` could drop a Bluetooth network
    /// (PAN) that Stop could not bring back, or None.
    ///
    /// A network the device shares with us shows as its `Network1`. One this
    /// computer shares with a device (BlueZ's network server) does not: it
    /// is only a `bnepN` interface, and nothing says which device it is
    /// for. So any `bnep` interface that is not an outgoing `Network1`
    /// session blocks every disconnect, and so does not being able to look.
    fn sharing(&self, path: &str, alias: &str) -> Result<Option<String>, String> {
        let objects = self.managed()?;
        let mut outgoing = std::collections::HashSet::new();
        for (p, i) in &objects {
            let Some(n) = i.get("org.bluez.Network1") else { continue };
            if !n.get("Connected").and_then(|v| bool::try_from(v).ok()).unwrap_or(false) {
                continue;
            }
            if p.as_str() == path {
                return Ok(Some(format!("{alias:?} is sharing a network connection")));
            }
            if let Some(name) = n
                .get("Interface")
                .and_then(|v| String::try_from(v.try_clone().ok()?).ok())
            {
                outgoing.insert(name);
            }
        }
        let Some(net_dir) = &self.net_dir else {
            return Ok(None);
        };
        let entries = match std::fs::read_dir(net_dir) {
            Ok(entries) => entries,
            Err(_) => {
                return Ok(Some(
                    "could not check whether this computer shares its network over Bluetooth".into(),
                ));
            }
        };
        for entry in entries {
            let Ok(entry) = entry else {
                return Ok(Some(
                    "could not check whether this computer shares its network over Bluetooth".into(),
                ));
            };
            let name = entry.file_name().to_string_lossy().into_owned();
            if name.starts_with("bnep") && !outgoing.contains(&name) {
                return Ok(Some("this computer is sharing its network over Bluetooth".into()));
            }
        }
        Ok(None)
    }

    /// Every device BlueZ knows, and whether any adapter is powered.
    pub fn devices(&self) -> Result<(Vec<Device>, bool), String> {
        let objects = self.managed()?;
        let s = |p: &HashMap<String, OwnedValue>, k: &str| {
            p.get(k)
                .and_then(|v| String::try_from(v.try_clone().ok()?).ok())
                .unwrap_or_default()
        };
        let b =
            |p: &HashMap<String, OwnedValue>, k: &str| p.get(k).and_then(|v| bool::try_from(v).ok()).unwrap_or(false);
        let powered = objects
            .values()
            .filter_map(|i| i.get("org.bluez.Adapter1"))
            .any(|a| b(a, "Powered"));
        let mut devices: Vec<Device> = objects
            .iter()
            .filter_map(|(path, i)| {
                let d = i.get("org.bluez.Device1")?;
                Some(Device {
                    path: path.to_string(),
                    alias: s(d, "Alias"),
                    name: s(d, "Name"),
                    icon: s(d, "Icon"),
                    paired: b(d, "Paired"),
                    connected: b(d, "Connected"),
                })
            })
            .collect();
        devices.sort_by(|x, y| x.path.cmp(&y.path));
        Ok((devices, powered))
    }

    /// Connect or disconnect the paired device `asked` names, waiting for it.
    pub fn set(&self, connect: bool, asked: &str) -> Result<&'static str, String> {
        let started = std::time::Instant::now();
        match self.plan(connect, asked)? {
            Plan::Nothing(via) => Ok(via),
            Plan::Call(call) => {
                self.preflight(&call)?;
                self.in_time(started)?;
                self.apply(&call)
            }
        }
    }

    /// Pick the device and decide what to call (a quick read of BlueZ's
    /// objects); `apply` then makes the call, which can take seconds.
    pub fn plan(&self, connect: bool, asked: &str) -> Result<Plan, String> {
        let (devices, powered) = self.devices()?;
        let device = bluetooth::pick(&devices, asked)?;
        if device.connected == connect {
            return Ok(Plan::Nothing(if connect {
                "bluez-already-connected"
            } else {
                "bluez-already-disconnected"
            }));
        }
        if connect && !powered {
            return Err("bluetooth_off: Bluetooth is turned off".into());
        }
        Ok(Plan::Call(Call {
            path: device.path.clone(),
            alias: device.alias.clone(),
            connect,
        }))
    }

    /// Checks that need another read of BlueZ, made where Stop can still
    /// win (the worker, before the call). Stop undoes a Disconnect with
    /// Device1.Connect, which brings back only auto-connectable profiles. A
    /// network shared over Bluetooth (PAN, either way) is not one of them:
    /// refuse rather than leave it down.
    pub fn preflight(&self, call: &Call) -> Result<(), String> {
        if !call.connect
            && let Some(why) = self.sharing(&call.path, &call.alias)?
        {
            return Err(format!(
                "bluetooth_failed: {why}; disconnect it in Settings. Nothing was changed"
            ));
        }
        Ok(())
    }

    fn call(&self, path: &str, method: &str) -> zbus::Result<zbus::Message> {
        self.conn
            .call_method(Some("org.bluez"), path, Some("org.bluez.Device1"), method, &())
    }

    pub fn apply(&self, call: &Call) -> Result<&'static str, String> {
        let method = if call.connect { "Connect" } else { "Disconnect" };
        if let Err(err) = self.call(&call.path, method) {
            if call.connect && timed_out(&err) {
                // Our Connect may still be in progress inside BlueZ and would
                // connect after we reported failure (or after Stop). BlueZ
                // documents Disconnect as cancelling a pending Connect. Only
                // for our own timeout: an error BlueZ answered (InProgress,
                // AlreadyConnected...) may be another client's connection.
                self.cancel(call);
            } else if timed_out(&err) {
                // BlueZ starts tearing profiles down before it answers, so a
                // Disconnect we gave up on may still land after we report
                // failure (or Stop). Watch for it and reconnect if it does.
                self.reconnect_if_dropped(&call.path);
            }
            return Err(format!("bluetooth_failed: {method} {:?}: {err}", call.alias));
        }
        Ok(if call.connect {
            "bluez-connect"
        } else {
            "bluez-disconnect"
        })
    }

    /// After a Disconnect timed out: watch (reads start for up to
    /// CALL_TIMEOUT; each can take that long itself) for the device to drop, then Connect it again. Still connected by then: the
    /// Disconnect did not land, and nothing is done.
    fn reconnect_if_dropped(&self, path: &str) {
        let end = std::time::Instant::now() + CALL_TIMEOUT;
        while std::time::Instant::now() < end {
            let connected = self
                .devices()
                .map(|(devices, _)| devices.iter().any(|d| d.path == path && d.connected));
            if connected == Ok(false) {
                let _ = self.call(path, "Connect");
                return;
            }
            std::thread::sleep(std::time::Duration::from_millis(100));
        }
    }

    /// Stop pressed while `call` runs: a Connect is cancelled (or undone if
    /// it just landed). A pending Disconnect is left to finish, then undone
    /// by [`Bluez::undo`].
    pub fn cancel(&self, call: &Call) {
        if call.connect {
            let _ = self.call(&call.path, "Disconnect");
        }
    }

    /// Stop won after `call` succeeded: put the device back as it was
    /// (disconnect what was connected, reconnect what was disconnected).
    pub fn undo(&self, call: &Call) {
        let method = if call.connect { "Disconnect" } else { "Connect" };
        let _ = self.call(&call.path, method);
    }
}

/// What `Bluez::plan` decided.
pub enum Plan {
    /// Already as asked: no call.
    Nothing(&'static str),
    Call(Call),
}

/// One Connect or Disconnect on one device.
#[derive(Debug, Clone)]
pub struct Call {
    path: String,
    alias: String,
    connect: bool,
}

/// A `bluetooth` line in flight on its own thread, so the session keeps
/// reading the stop shortcut while BlueZ works (up to `CALL_TIMEOUT`).
///
/// Stop and the call are ordered through `stage`: a Stop before the worker
/// dispatches suppresses the call; a Stop after it sends Disconnect at once
/// (BlueZ cancels a pending Connect) and the worker sends it again once
/// Connect has answered, so a Connect that lands after Stop (or after our
/// Disconnect overtook it) is undone. Dropping a running call stops it.
pub struct Running {
    bluez: Arc<Bluez>,
    call: Option<Call>,
    stage: Arc<Mutex<Stage>>,
    done: mpsc::Receiver<Result<&'static str, String>>,
    result: Option<Result<&'static str, String>>,
}

#[derive(Debug, Clone, Copy, PartialEq)]
enum Stage {
    Waiting,
    Sent,
    /// BlueZ answered (done, refused or timed out and already cleaned up).
    /// Until the session takes the result, Stop still undoes a Connect
    /// that succeeded.
    Answered,
    Stopped,
}

const STOPPED: &str = "bad_command: stopped by the user";

impl Running {
    /// Plan now (errors such as an unknown device come back at once), then
    /// make the call on a thread.
    pub fn start(bluez: Bluez, connect: bool, asked: &str) -> Result<Running, String> {
        let started = std::time::Instant::now();
        let bluez = Arc::new(bluez);
        let stage = Arc::new(Mutex::new(Stage::Waiting));
        let (tx, done) = mpsc::channel();
        let (call, result) = match bluez.plan(connect, asked)? {
            Plan::Nothing(via) => (None, Some(Ok(via))),
            Plan::Call(call) => {
                let (b, c, st) = (bluez.clone(), call.clone(), stage.clone());
                std::thread::spawn(move || {
                    let _ = tx.send(Running::work(&b, &c, &st, started));
                });
                (Some(call), None)
            }
        };
        Ok(Running {
            bluez,
            call,
            stage,
            done,
            result,
        })
    }

    fn work(
        bluez: &Bluez,
        call: &Call,
        stage: &Mutex<Stage>,
        started: std::time::Instant,
    ) -> Result<&'static str, String> {
        // On this thread, so Stop stays responsive while BlueZ answers; a
        // Stop that came meanwhile wins below, before anything is sent.
        let checked = bluez.preflight(call).and_then(|()| bluez.in_time(started));
        {
            let mut st = stage.lock().unwrap_or_else(|p| p.into_inner());
            if *st == Stage::Stopped {
                return Err(STOPPED.into());
            }
            checked?;
            *st = Stage::Sent;
        }
        let r = bluez.apply(call);
        let mut st = stage.lock().unwrap_or_else(|p| p.into_inner());
        if *st == Stage::Stopped {
            // Stopped while BlueZ worked. Undo only a call that succeeded:
            // a refused one (InProgress, AlreadyConnected) may be another
            // client's connection, and a timed-out one was cancelled already.
            if r.is_ok() {
                bluez.undo(call);
            }
            return Err(STOPPED.into());
        }
        *st = Stage::Answered;
        r
    }
}

impl Pending for Running {
    fn poll(&mut self) -> Option<Result<&'static str, String>> {
        let r = self.result.take().or_else(|| match self.done.try_recv() {
            Ok(r) => Some(r),
            Err(mpsc::TryRecvError::Empty) => None,
            Err(mpsc::TryRecvError::Disconnected) => Some(Err("bluetooth_failed: the call ended".into())),
        });
        if r.is_some() {
            self.call = None; // finished: nothing left to stop
        }
        r
    }

    fn cancel(&mut self) {
        let Some(call) = self.call.take() else {
            return;
        };
        let was = std::mem::replace(
            &mut *self.stage.lock().unwrap_or_else(|p| p.into_inner()),
            Stage::Stopped,
        );
        match was {
            // Cancel a pending Connect now; the worker repeats it once
            // Connect answers, in case this overtook it.
            Stage::Sent => {
                self.bluez.cancel(&call);
                // Do not return (and let the client exit) before the worker
                // has repeated the cancel or undone the call: a Disconnect
                // is only reversed once BlueZ has answered it.
                // Worst case after a timed-out Disconnect: the call, the
                // watch window, a last read started at its end (each read
                // can take CALL_TIMEOUT), and the Connect that undoes it.
                let wait = 4 * CALL_TIMEOUT + std::time::Duration::from_secs(1);
                if let Ok(r) = self.done.recv_timeout(wait) {
                    self.result = Some(r);
                }
            }
            // BlueZ answered but the session never took the result: undo a
            // call that succeeded, as if Stop had come a moment sooner.
            // The worker sends right after `Answered`, so this wait is brief.
            Stage::Answered => {
                if let Ok(Ok(_)) = self.done.recv_timeout(std::time::Duration::from_secs(1)) {
                    self.bluez.undo(&call);
                }
                self.result = Some(Err(STOPPED.into()));
            }
            Stage::Waiting | Stage::Stopped => {}
        }
    }
}

impl Drop for Running {
    fn drop(&mut self) {
        self.cancel();
    }
}
