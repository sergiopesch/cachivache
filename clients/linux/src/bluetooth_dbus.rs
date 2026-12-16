//! Bluetooth over BlueZ's D-Bus API (`org.bluez` on the system bus):
//! list devices, then `Device1.Connect` or `Device1.Disconnect` on the one
//! `bluetooth::pick` chose. Never pairs, trusts or powers the adapter on.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, mpsc};
use std::time::{Duration, Instant};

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
    /// The bus to open a connection with a shorter timeout on: None for
    /// the system bus.
    address: Option<String>,
    /// The longest any one call may take.
    call_timeout: Duration,
    /// The kernel's network interfaces (`/sys/class/net`), where a
    /// Bluetooth network session shows up as `bnepN`. None on a private
    /// bus (tests): the host's interfaces are not that fake BlueZ's.
    net_dir: Option<std::path::PathBuf>,
    /// Everything, from the request to the last recovery call, ends this
    /// long after the request (see [`BUDGET`]).
    budget: Duration,
}

/// The brain waits 30 s for the answer. The reads, the call, the watch for
/// a Disconnect that timed out and the Connect that undoes it all share
/// one deadline this long after the request, with time to spare: each
/// call's timeout is cut to the time left, and a call that would have too
/// little is refused with nothing changed, rather than let a late
/// Disconnect land after the brain reported no answer.
const BUDGET: Duration = Duration::from_secs(26);

/// Kept after a Disconnect for the watch that reconnects it if it lands
/// after timing out, and after a Connect for the Disconnect that cancels it.
const RESERVE: Duration = Duration::from_secs(5);

/// The shortest time worth giving the Connect or Disconnect itself.
const MIN_CALL: Duration = Duration::from_secs(3);

const TOO_SLOW: &str = "bluetooth_failed: Bluetooth is answering too slowly to finish in time; nothing was changed";

/// How much of the call's window opening its connection may use.
const HANDSHAKE_SLACK: Duration = Duration::from_millis(250);

/// Each read while watching for a late Disconnect.
const WATCH_READ: Duration = Duration::from_secs(1);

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
            address: None,
            call_timeout: CALL_TIMEOUT,
            net_dir: Some(NET_DIR.into()),
            budget: BUDGET,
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
            address: Some(address.to_string()),
            call_timeout: timeout,
            net_dir: None,
            budget: BUDGET,
        })
    }

    /// A connection to the same bus whose calls give up after `timeout`.
    /// Opening it (the bus handshake, which `method_timeout` does not
    /// cover) is given `timeout` too; a handshake that takes longer is
    /// abandoned, and its connection closed unused once it opens.
    fn conn_with(&self, timeout: Duration) -> Result<Connection, String> {
        let address = self.address.clone();
        let (tx, rx) = mpsc::channel();
        std::thread::spawn(move || {
            let builder = match &address {
                Some(a) => zbus::blocking::connection::Builder::address(a.as_str()),
                None => zbus::blocking::connection::Builder::system(),
            };
            let _ = tx.send(
                builder
                    .map_err(e)
                    .and_then(|b| b.method_timeout(timeout).build().map_err(e)),
            );
        });
        match rx.recv_timeout(timeout) {
            Ok(conn) => conn,
            Err(_) => Err(TOO_SLOW.into()),
        }
    }

    /// The time [`RESERVE`] keeps, scaled down with a shorter call timeout
    /// (tests).
    fn reserve(&self) -> Duration {
        RESERVE.min(self.call_timeout)
    }

    /// The timeout for the Connect or Disconnect sent now: what is left
    /// before `deadline` after the reserve, at most a whole call. None
    /// when that is too short to be worth sending.
    fn call_window(&self, deadline: Instant) -> Option<Duration> {
        let left = deadline.saturating_duration_since(Instant::now());
        let window = left.saturating_sub(self.reserve()).min(self.call_timeout);
        (window >= MIN_CALL.min(self.call_timeout)).then_some(window)
    }

    /// BlueZ's objects. With a deadline the answer is waited for only
    /// until then (and not asked for once it has passed), so a slow BlueZ
    /// cannot use up the time the call needs. The read goes on the
    /// connection already open, from another thread: no new connection
    /// whose opening could stall, and the thread left behind ends by the
    /// connection's own timeout.
    fn managed(&self, deadline: Option<Instant>) -> Result<Managed, String> {
        let Some(deadline) = deadline else {
            return Bluez::read_objects(&self.conn);
        };
        let left = deadline
            .saturating_duration_since(Instant::now())
            .min(self.call_timeout);
        if left.is_zero() {
            return Err(TOO_SLOW.into());
        }
        let conn = self.conn.clone();
        let (tx, rx) = mpsc::channel();
        std::thread::spawn(move || {
            let _ = tx.send(Bluez::read_objects(&conn));
        });
        rx.recv_timeout(left).unwrap_or_else(|_| Err(TOO_SLOW.into()))
    }

    fn read_objects(conn: &Connection) -> Result<Managed, String> {
        let reply = conn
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

    /// Finish everything this soon after the request (tests).
    pub fn with_budget(mut self, budget: Duration) -> Bluez {
        self.budget = budget;
        self
    }

    /// Refuse when the reads so far leave the call no time to answer.
    fn in_time(&self, deadline: Instant) -> Result<(), String> {
        if self.call_window(deadline).is_none() {
            return Err(TOO_SLOW.into());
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
    fn sharing(&self, path: &str, alias: &str, deadline: Instant) -> Result<Option<String>, String> {
        let objects = self.managed(Some(deadline))?;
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
        self.devices_by(None)
    }

    /// As [`Bluez::devices`], read by `deadline` if one is given.
    fn devices_by(&self, deadline: Option<Instant>) -> Result<(Vec<Device>, bool), String> {
        let objects = self.managed(deadline)?;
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
        let deadline = Instant::now() + self.budget;
        match self.plan(connect, asked, deadline)? {
            Plan::Nothing(via) => Ok(via),
            Plan::Call(call) => {
                self.preflight(&call, deadline)?;
                self.in_time(deadline)?;
                self.apply(&call, deadline)
            }
        }
    }

    /// Pick the device and decide what to call (a quick read of BlueZ's
    /// objects); `apply` then makes the call, which can take seconds.
    pub fn plan(&self, connect: bool, asked: &str, deadline: Instant) -> Result<Plan, String> {
        let (devices, powered) = self.devices_by(Some(deadline))?;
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
    pub fn preflight(&self, call: &Call, deadline: Instant) -> Result<(), String> {
        if !call.connect
            && let Some(why) = self.sharing(&call.path, &call.alias, deadline)?
        {
            return Err(format!(
                "bluetooth_failed: {why}; disconnect it in Settings. Nothing was changed"
            ));
        }
        Ok(())
    }

    /// Call `method` on the device on `conn` and wait for the answer.
    fn call_on(conn: &Connection, path: &str, method: &str) -> zbus::Result<zbus::Message> {
        conn.call_method(Some("org.bluez"), path, Some("org.bluez.Device1"), method, &())
    }

    /// A connection for the Connect or Disconnect, whose timeout still fits
    /// the deadline once it is open: opening it takes time too, so the
    /// window is taken again then, and a second connection with the
    /// shorter window opened if it shrank. Err (nothing sent) when too
    /// little is left.
    fn call_conn(&self, deadline: Instant) -> Result<Connection, String> {
        let window = self.call_window(deadline).ok_or(TOO_SLOW)?;
        let conn = self.conn_with(window)?;
        // A slow handshake left less than the timeout the connection has:
        // refuse rather than let the call run past the deadline.
        match self.call_window(deadline) {
            Some(now) if window.saturating_sub(now) <= HANDSHAKE_SLACK => Ok(conn),
            _ => Err(TOO_SLOW.into()),
        }
    }

    /// Send `method` to the device without waiting for the answer: a
    /// recovery call that must not hold the deadline. It goes on another
    /// connection than the call it follows, so it may reach BlueZ first:
    /// the worker repeats a cancel once the Connect it cancels answers.
    fn send(&self, path: &str, method: &str) {
        let msg = zbus::Message::method_call(path, method)
            .and_then(|b| b.destination("org.bluez"))
            .and_then(|b| b.interface("org.bluez.Device1"))
            .and_then(|b| b.with_flags(zbus::message::Flags::NoReplyExpected))
            .and_then(|b| b.build(&()));
        if let Ok(msg) = msg {
            let _ = self.conn.send(&msg);
        }
    }

    pub fn apply(&self, call: &Call, deadline: Instant) -> Result<&'static str, String> {
        let conn = self.call_conn(deadline)?;
        self.apply_on(&conn, call, deadline)
    }

    /// As [`Bluez::apply`], on a connection [`Bluez::call_conn`] opened.
    fn apply_on(&self, conn: &Connection, call: &Call, deadline: Instant) -> Result<&'static str, String> {
        let method = if call.connect { "Connect" } else { "Disconnect" };
        if let Err(err) = Bluez::call_on(conn, &call.path, method) {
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
                self.reconnect_if_dropped(&call.path, deadline);
            }
            return Err(format!("bluetooth_failed: {method} {:?}: {err}", call.alias));
        }
        Ok(if call.connect {
            "bluez-connect"
        } else {
            "bluez-disconnect"
        })
    }

    /// After a Disconnect timed out: watch for the device to drop until
    /// `deadline`, each read cut short, then send Connect without waiting
    /// for it. Still connected by then: the Disconnect did not land, and
    /// nothing is done.
    fn reconnect_if_dropped(&self, path: &str, deadline: Instant) {
        let read = WATCH_READ.min(self.call_timeout);
        while Instant::now() < deadline {
            // Each read is cut to `read`, and the last to the time left.
            let by = (Instant::now() + read).min(deadline);
            let connected = self
                .devices_by(Some(by))
                .map(|(devices, _)| devices.iter().any(|d| d.path == path && d.connected));
            if connected == Ok(false) {
                self.send(path, "Connect");
                return;
            }
            std::thread::sleep(Duration::from_millis(100).min(deadline.saturating_duration_since(Instant::now())));
        }
    }

    /// Stop pressed while `call` runs: a Connect is cancelled (or undone if
    /// it just landed), without waiting for BlueZ to answer. A pending
    /// Disconnect is left to finish, then undone by [`Bluez::undo`].
    pub fn cancel(&self, call: &Call) {
        if call.connect {
            self.send(&call.path, "Disconnect");
        }
    }

    /// Stop won after `call` succeeded: put the device back as it was
    /// (disconnect what was connected, reconnect what was disconnected),
    /// waiting for BlueZ until `deadline` at the latest.
    pub fn undo(&self, call: &Call, deadline: Instant) {
        let method = if call.connect { "Disconnect" } else { "Connect" };
        let left = deadline
            .saturating_duration_since(Instant::now())
            .min(self.call_timeout);
        // Without a connection of its own in time (no time left, or the bus
        // refused or stalled the handshake, which is bounded too), it goes
        // on the connection already open, without waiting.
        match (!left.is_zero()).then(|| self.conn_with(left)) {
            Some(Ok(conn)) => {
                let _ = Bluez::call_on(&conn, &call.path, method);
            }
            _ => self.send(&call.path, method),
        }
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
    /// When everything, recovery included, has ended.
    deadline: Instant,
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
        let deadline = Instant::now() + bluez.budget;
        let bluez = Arc::new(bluez);
        let stage = Arc::new(Mutex::new(Stage::Waiting));
        let (tx, done) = mpsc::channel();
        let (call, result) = match bluez.plan(connect, asked, deadline)? {
            Plan::Nothing(via) => (None, Some(Ok(via))),
            Plan::Call(call) => {
                let (b, c, st) = (bluez.clone(), call.clone(), stage.clone());
                std::thread::spawn(move || {
                    let _ = tx.send(Running::work(&b, &c, &st, deadline));
                });
                (Some(call), None)
            }
        };
        Ok(Running {
            bluez,
            call,
            deadline,
            stage,
            done,
            result,
        })
    }

    fn work(bluez: &Bluez, call: &Call, stage: &Mutex<Stage>, deadline: Instant) -> Result<&'static str, String> {
        // On this thread, so Stop stays responsive while BlueZ answers; a
        // Stop that came meanwhile wins below, before anything is sent.
        // The call's connection is opened here too, before `Sent`: a Stop
        // during a slow handshake then wins, with nothing sent.
        let conn = bluez
            .preflight(call, deadline)
            .and_then(|()| bluez.in_time(deadline))
            .and_then(|()| bluez.call_conn(deadline));
        let conn = {
            let mut st = stage.lock().unwrap_or_else(|p| p.into_inner());
            if *st == Stage::Stopped {
                return Err(STOPPED.into());
            }
            let conn = conn?;
            bluez.in_time(deadline)?;
            *st = Stage::Sent;
            conn
        };
        let r = bluez.apply_on(&conn, call, deadline);
        let mut st = stage.lock().unwrap_or_else(|p| p.into_inner());
        if *st == Stage::Stopped {
            // Stopped while BlueZ worked. Undo only a call that succeeded:
            // a refused one (InProgress, AlreadyConnected) may be another
            // client's connection, and a timed-out one was cancelled already.
            if r.is_ok() {
                bluez.undo(call, deadline);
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
                // Everything the worker does ends by the deadline.
                let wait = self.deadline.saturating_duration_since(Instant::now()) + Duration::from_secs(1);
                if let Ok(r) = self.done.recv_timeout(wait) {
                    self.result = Some(r);
                }
            }
            // BlueZ answered but the session never took the result: undo a
            // call that succeeded, as if Stop had come a moment sooner.
            // The worker sends right after `Answered`, so this wait is brief.
            Stage::Answered => {
                if let Ok(Ok(_)) = self.done.recv_timeout(Duration::from_secs(1)) {
                    self.bluez.undo(&call, self.deadline);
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
