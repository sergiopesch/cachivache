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

/// A call's answer: Err carries whether it went unanswered in time.
type Answer = Result<(), (bool, String)>;

pub struct Bluez {
    conn: Connection,
    /// The longest any one call may take.
    call_timeout: Duration,
    /// The kernel's network interfaces (`/sys/class/net`), where a
    /// Bluetooth network session shows up as `bnepN`. None on a private
    /// bus (tests): the host's interfaces are not that fake BlueZ's.
    net_dir: Option<std::path::PathBuf>,
    /// Everything, from the request to the last recovery call, ends this
    /// long after the request (see [`BUDGET`]).
    budget: Duration,
    /// Tests: how long the worker pauses, holding the Stop lock, just
    /// before its last time check.
    pause_before_send: Duration,
    /// Tests: how long each bus write stalls (a socket not taking writes).
    write_stall: Duration,
    /// Set when a recovery call (a cancel, an undo, a reconnect) could not
    /// be confirmed: Stop then tells the user what to check.
    unconfirmed: std::sync::atomic::AtomicBool,
}

/// What a Stop whose undo could not be confirmed says, after the error.
pub const UNDO_UNCONFIRMED: &str =
    "bluetooth: Stop could not confirm that the Bluetooth change was undone; check Bluetooth in Settings";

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

const TOO_SLOW: &str = "bluetooth_failed: Bluetooth is answering too slowly to finish in time; nothing was changed";

const NET_DIR: &str = "/sys/class/net";

/// The longest a call's write to the bus may take (the worker holds the
/// Stop lock meanwhile). A write not done by then is abandoned and the
/// connection closed, so it never reaches BlueZ: the call fails with
/// nothing changed. Each command opens its own connection.
const WRITE_WAIT: Duration = Duration::from_millis(500);

const NOT_TAKING: &str = "bluetooth_failed: the Bluetooth service is not taking requests; nothing was changed";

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
            call_timeout: CALL_TIMEOUT,
            net_dir: Some(NET_DIR.into()),
            budget: BUDGET,
            pause_before_send: Duration::ZERO,
            write_stall: Duration::ZERO,
            unconfirmed: Default::default(),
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
            call_timeout: timeout,
            net_dir: None,
            budget: BUDGET,
            pause_before_send: Duration::ZERO,
            write_stall: Duration::ZERO,
            unconfirmed: Default::default(),
        })
    }

    /// The time [`RESERVE`] keeps, scaled down with a shorter call timeout
    /// (tests).
    fn reserve(&self) -> Duration {
        RESERVE.min(self.call_timeout)
    }

    /// The timeout for `call` sent now: a whole call, so the bus and we
    /// give up on it together and its answer, a refusal included, is never
    /// missed; with the reserve after it for the recovery. None when that
    /// no longer fits before `deadline`: BlueZ may finish a Disconnect as
    /// late as the bus lets the call wait, and the watch that undoes a late
    /// one must still be running then; a Connect that BlueZ refuses late
    /// (another client's attempt in progress) must not be cancelled.
    fn call_window(&self, deadline: Instant) -> Option<Duration> {
        let left = deadline.saturating_duration_since(Instant::now());
        (left >= self.call_timeout + self.reserve()).then_some(self.call_timeout)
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

    /// Pause the worker this long just before its last time check, holding
    /// the Stop lock (tests: Stop arriving in that gap).
    pub fn with_pause_before_send(mut self, pause: Duration) -> Bluez {
        self.pause_before_send = pause;
        self
    }

    /// Stall every bus write this long (tests: a bus socket that stopped
    /// taking writes).
    pub fn with_write_stall(mut self, stall: Duration) -> Bluez {
        self.write_stall = stall;
        self
    }

    /// Send `method` as a call does and return once the caller would go
    /// on (tests: how long a stalled write holds the Stop lock).
    #[doc(hidden)]
    pub fn dispatch_for_test(&self, path: &str, method: &'static str, until: Instant) -> Result<(), String> {
        self.dispatch(path, method, until).map(drop)
    }

    /// Send `method` without waiting for an answer, as a recovery with no
    /// time left does (tests).
    #[doc(hidden)]
    pub fn send_for_test(&self, path: &str, method: &str) {
        self.send(path, method);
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
        Ok(Bluez::parse(&self.managed(deadline)?))
    }

    /// The devices in BlueZ's `objects`, and whether any adapter is powered.
    fn parse(objects: &Managed) -> (Vec<Device>, bool) {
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
        (devices, powered)
    }

    /// Connect or disconnect the paired device `asked` names, waiting for it.
    pub fn set(&self, connect: bool, asked: &str) -> Result<&'static str, String> {
        let deadline = Instant::now() + self.budget;
        match self.plan(connect, asked, false, deadline)? {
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
    /// `exact`: `asked` is the exact alias of one device (a card's Undo).
    pub fn plan(&self, connect: bool, asked: &str, exact: bool, deadline: Instant) -> Result<Plan, String> {
        let (devices, powered) = self.devices_by(Some(deadline))?;
        let device = if exact {
            bluetooth::pick_exact(&devices, asked)?
        } else {
            bluetooth::pick(&devices, asked)?
        };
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

    /// Send `method` to the device without waiting for the answer: a
    /// recovery call that must not hold the deadline. It goes on the open
    /// connection, after the call it follows, so BlueZ gets them in order.
    fn send(&self, path: &str, method: &str) {
        let msg = zbus::Message::method_call(path, method)
            .and_then(|b| b.destination("org.bluez"))
            .and_then(|b| b.interface("org.bluez.Device1"))
            .and_then(|b| b.with_flags(zbus::message::Flags::NoReplyExpected))
            .and_then(|b| b.build(&()));
        let Ok(msg) = msg else {
            return;
        };
        // Bounded as any call's write: never left to land later.
        let write_by = Instant::now() + WRITE_WAIT;
        let (conn, stall) = (self.conn.clone(), self.write_stall);
        let (wrote, written) = mpsc::channel();
        std::thread::spawn(move || {
            let _ = wrote.send(write_within(&conn, &msg, write_by, stall));
        });
        let _ = written.recv_timeout(WRITE_WAIT + Duration::from_secs(1));
    }

    /// Send `method` to the device on the connection already open: on its
    /// way to BlueZ before this returns (and ahead of anything sent after).
    /// A write not done within [`WRITE_WAIT`] (or by `until`) is abandoned
    /// and the connection closed, so it never reaches BlueZ, and this
    /// fails with nothing sent. The answer arrives on the
    /// returned channel, from a thread that listens for it until `until`
    /// and then ends (releasing its hold on the connection). Err carries
    /// whether it went unanswered in time.
    fn dispatch(&self, path: &str, method: &'static str, until: Instant) -> Result<mpsc::Receiver<Answer>, String> {
        use futures_lite::StreamExt;
        let msg = zbus::Message::method_call(path, method)
            .and_then(|b| b.destination("org.bluez"))
            .and_then(|b| b.interface("org.bluez.Device1"))
            .and_then(|b| b.build(&()))
            .map_err(e)?;
        let serial = msg.primary_header().serial_num();
        let conn = self.conn.clone();
        let stall = self.write_stall;
        let (tx, rx) = mpsc::channel();
        let (wrote, written) = mpsc::channel();
        // The write too is on the helper: a bus that stopped taking writes
        // holds the caller (and the Stop lock) for WRITE_WAIT at most.
        let write_by = until.min(Instant::now() + WRITE_WAIT);
        std::thread::spawn(move || {
            // Listening before sending, so the answer cannot be missed.
            let mut incoming = zbus::MessageStream::from(conn.inner());
            let sent = write_within(&conn, &msg, write_by, stall);
            let failed = sent.is_err();
            let _ = wrote.send(sent);
            if failed {
                return;
            }
            let reply = async {
                while let Some(m) = incoming.next().await {
                    match m {
                        Ok(m) if m.header().reply_serial() == Some(serial) => return Some(m),
                        _ => {}
                    }
                }
                None
            };
            let give_up = async {
                async_io::Timer::at(until).await;
                None
            };
            let Some(m) = zbus::block_on(futures_lite::future::or(reply, give_up)) else {
                return;
            };
            let r = match m.message_type() {
                zbus::message::Type::Error => {
                    let err = zbus::Error::from(m);
                    Err((timed_out(&err), err.to_string()))
                }
                _ => Ok(()),
            };
            let _ = tx.send(r);
        });
        // The helper decides by `write_by`; the slack only covers it being
        // scheduled late. Still undecided after that: it may yet be sent,
        // so it counts as sent (Stop undoes it).
        let wait = write_by.saturating_duration_since(Instant::now()) + Duration::from_secs(1);
        match written.recv_timeout(wait) {
            Ok(Ok(())) | Err(mpsc::RecvTimeoutError::Timeout) => Ok(rx),
            Ok(Err(err)) => Err(err),
            Err(mpsc::RecvTimeoutError::Disconnected) => Err("bluetooth_failed: the call ended".into()),
        }
    }

    /// As [`Bluez::dispatch`], waiting for the answer for `wait` at most.
    fn call_within(&self, path: &str, method: &'static str, wait: Duration) -> Answer {
        match self.dispatch(path, method, Instant::now() + wait) {
            Ok(answer) => answer
                .recv_timeout(wait)
                .unwrap_or_else(|_| Err((true, "no answer in time".to_string()))),
            Err(err) => Err((false, err)),
        }
    }

    /// Make `call`: refused with nothing sent when its whole wait and the
    /// reserve no longer fit before `deadline`.
    pub fn apply(&self, call: &Call, deadline: Instant) -> Result<&'static str, String> {
        let window = self.call_window(deadline).ok_or(TOO_SLOW)?;
        let answer = self.dispatch(&call.path, call.method(), deadline)?;
        self.finish(call, answer, window, deadline).0
    }

    /// Wait for the answer to `call`, sent already, for `window`, and
    /// clean up after a call that went unanswered. Also says whether an
    /// unanswered Connect was cancelled: that cancel's own outcome (marked
    /// if not confirmed) then stands for any undo.
    fn finish(
        &self,
        call: &Call,
        answer: mpsc::Receiver<Answer>,
        window: Duration,
        deadline: Instant,
    ) -> (Result<&'static str, String>, bool) {
        let method = call.method();
        let (late, result) = match answer.recv_timeout(window) {
            Ok(result) => (None, result),
            // Still unanswered: a late answer may yet come (the listener
            // runs until the deadline), keep it for the recovery watch.
            Err(_) => (Some(answer), Err((true, "no answer in time".to_string()))),
        };
        if let Err((timed_out, err)) = result {
            if call.connect && timed_out {
                // Our Connect may still be in progress inside BlueZ and would
                // connect after we reported failure (or after Stop). BlueZ
                // documents Disconnect as cancelling a pending Connect. Only
                // for our own timeout: an error BlueZ answered (InProgress,
                // AlreadyConnected...) may be another client's connection.
                // Waited for (until the deadline), so a retry cannot find
                // the device connected and then lose it to this cancel.
                self.settle(&call.path, "Disconnect", deadline);
                return (Err(format!("bluetooth_failed: {method} {:?}: {err}", call.alias)), true);
            } else if timed_out {
                // BlueZ starts tearing profiles down before it answers, so a
                // Disconnect we gave up on may still land after we report
                // failure (or Stop). Watch for it and reconnect if it does.
                self.reconnect_if_dropped(&call.path, late, deadline);
            }
            return (
                Err(format!("bluetooth_failed: {method} {:?}: {err}", call.alias)),
                false,
            );
        }
        let done = if call.connect {
            "bluez-connect"
        } else {
            "bluez-disconnect"
        };
        (Ok(done), false)
    }

    /// After a Disconnect timed out: watch for the device to drop until
    /// `deadline`, then reconnect it, waiting for BlueZ until the deadline
    /// (or sending Connect without waiting once no time is left). The drop
    /// shows either in a read of BlueZ's objects or in a late success of
    /// the Disconnect itself (`late`), whichever comes first: a slow read
    /// must not hide an answer that came in time to undo it. Still
    /// connected by the deadline: the Disconnect did not land, and nothing
    /// is done.
    fn reconnect_if_dropped(&self, path: &str, mut late: Option<mpsc::Receiver<Answer>>, deadline: Instant) {
        let mut read: Option<mpsc::Receiver<Result<Managed, String>>> = None;
        let mut next_read = Instant::now();
        // When the last read that answered, started, showing it still
        // connected (None once a read fails). Only a recent one shows it
        // stayed connected: a Disconnect can land after an early read.
        let mut seen: Option<Instant> = None;
        let mut started = Instant::now();
        // Whether the Disconnect may still land after the watch: until
        // BlueZ refuses it, a connected read does not rule that out. Only
        // entered after a timeout (ours, or the bus's NoReply/TimedOut),
        // so it starts pending either way.
        let mut pending = true;
        let dropped = loop {
            // Answers already queued count even if the clock has just
            // run out: they came in time.
            if let Some(rx) = &late {
                match rx.try_recv() {
                    Ok(Ok(())) => break true,
                    Err(mpsc::TryRecvError::Empty) => {}
                    // Refused: it will not land, only the reads can tell
                    // whether it did. Timed out or gone: it still may.
                    answer => {
                        if let Ok(Err((false, _))) = answer {
                            pending = false;
                        }
                        late = None;
                    }
                }
            }
            if let Some(rx) = &read {
                match rx.try_recv() {
                    Err(mpsc::TryRecvError::Empty) => {}
                    answer => {
                        seen = None;
                        if let Ok(Ok(objects)) = answer {
                            if !Bluez::parse(&objects).0.iter().any(|d| d.path == path && d.connected) {
                                break true;
                            }
                            seen = Some(started);
                        }
                        read = None;
                        next_read = Instant::now() + Duration::from_millis(100);
                    }
                }
            }
            let now = Instant::now();
            if now >= deadline {
                break false;
            }
            if read.is_none() && now >= next_read {
                // One read at a time, on the open connection; a slow BlueZ
                // may hold it up to the deadline.
                let conn = self.conn.clone();
                let (tx, rx) = mpsc::channel();
                started = Instant::now();
                std::thread::spawn(move || {
                    let _ = tx.send(Bluez::read_objects(&conn));
                });
                read = Some(rx);
            }
            std::thread::sleep(Duration::from_millis(10).min(deadline.saturating_duration_since(Instant::now())));
        };
        if !dropped {
            // Reads start every 100 ms: a connected one should be this fresh.
            if pending || !seen.is_some_and(|at| deadline.saturating_duration_since(at) <= Duration::from_secs(1)) {
                self.mark_unconfirmed();
            }
            return;
        }
        self.settle(path, "Connect", deadline);
    }

    /// A recovery call: waited for until `deadline` on the open
    /// connection, or only sent once no time is left. Not confirmed (no
    /// answer in time, only sent, not sent, or refused): marked for Stop to
    /// report. A Disconnect that BlueZ answers with NotConnected found the
    /// device disconnected, which is what it was for.
    fn settle(&self, path: &str, method: &'static str, deadline: Instant) {
        let left = deadline
            .saturating_duration_since(Instant::now())
            .min(self.call_timeout);
        let confirmed = if left.is_zero() {
            self.send(path, method);
            false
        } else {
            match self.call_within(path, method, left) {
                Ok(()) => true,
                Err((_, err)) => method == "Disconnect" && not_connected(&err),
            }
        };
        if !confirmed {
            self.mark_unconfirmed();
        }
    }

    fn mark_unconfirmed(&self) {
        self.unconfirmed.store(true, std::sync::atomic::Ordering::SeqCst);
    }

    /// Whether a recovery call so far could not be confirmed.
    fn was_unconfirmed(&self) -> bool {
        self.unconfirmed.load(std::sync::atomic::Ordering::SeqCst)
    }

    /// Stop pressed while `call` runs: a Connect is cancelled (or undone if
    /// it just landed) at once; its answer, listened for until `deadline`,
    /// comes on the returned channel. BlueZ answers the Connect it cancels
    /// before the link is torn down, so only this answer shows the cancel
    /// finished. A pending Disconnect is left to finish, then undone by
    /// [`Bluez::undo`].
    pub fn cancel(&self, call: &Call, deadline: Instant) -> Option<mpsc::Receiver<Answer>> {
        if !call.connect {
            return None;
        }
        match self.dispatch(&call.path, "Disconnect", deadline) {
            Ok(answer) => Some(answer),
            // Sent without waiting. Not confirmed, unless the worker
            // undoes a Connect that succeeds after all.
            Err(_) => {
                self.send(&call.path, "Disconnect");
                None
            }
        }
    }

    /// Stop won after `call` succeeded: put the device back as it was
    /// (disconnect what was connected, reconnect what was disconnected),
    /// waiting for BlueZ until `deadline` at the latest.
    pub fn undo(&self, call: &Call, deadline: Instant) {
        let method = if call.connect { "Disconnect" } else { "Connect" };
        self.settle(&call.path, method, deadline);
    }
}

/// Write `msg` to the bus if that is done by `write_by` (after `stall`,
/// tests). Time is checked first: once it is up, the write is not even
/// tried. Not done in time: the write is dropped and the connection closed,
/// so a partly written call is never completed (the bus only delivers
/// whole messages), and it never reaches BlueZ.
fn write_within(conn: &Connection, msg: &zbus::Message, write_by: Instant, stall: Duration) -> Result<(), String> {
    let write = async {
        if !stall.is_zero() {
            async_io::Timer::after(stall).await;
        }
        Some(conn.inner().send(msg).await.map_err(e))
    };
    let late = async {
        async_io::Timer::at(write_by).await;
        None
    };
    match zbus::block_on(futures_lite::future::or(late, write)) {
        Some(sent) => sent,
        None => {
            let _ = zbus::block_on(conn.inner().clone().close());
            Err(NOT_TAKING.to_string())
        }
    }
}

/// Whether a call's error is BlueZ saying the device is not connected.
fn not_connected(err: &str) -> bool {
    const NAME: &str = "org.bluez.Error.NotConnected";
    err == NAME || err.strip_prefix(NAME).is_some_and(|rest| rest.starts_with(':'))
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

impl Call {
    fn method(&self) -> &'static str {
        if self.connect { "Connect" } else { "Disconnect" }
    }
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
    /// The alias of the device a call changed, once it succeeded: the brain's
    /// Undo names this exact device, never the user's words ("headphones").
    changed: Option<String>,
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
    /// Stopped, and the worker undid the call, which had succeeded: the
    /// undo's own answer says whether the device was put back, whatever
    /// became of Stop's earlier cancel.
    Undone,
}

const STOPPED: &str = "bad_command: stopped by the user";

impl Running {
    /// Plan now (errors such as an unknown device come back at once), then
    /// make the call on a thread.
    pub fn start(bluez: Bluez, connect: bool, asked: &str) -> Result<Running, String> {
        Running::start_matching(bluez, connect, asked, false)
    }

    /// `start`, naming the device by its exact alias when `exact`.
    pub fn start_matching(bluez: Bluez, connect: bool, asked: &str, exact: bool) -> Result<Running, String> {
        let deadline = Instant::now() + bluez.budget;
        let bluez = Arc::new(bluez);
        let stage = Arc::new(Mutex::new(Stage::Waiting));
        let (tx, done) = mpsc::channel();
        let (call, result) = match bluez.plan(connect, asked, exact, deadline)? {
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
            changed: None,
        })
    }

    fn work(bluez: &Bluez, call: &Call, stage: &Mutex<Stage>, deadline: Instant) -> Result<&'static str, String> {
        // On this thread, so Stop stays responsive while BlueZ answers; a
        // Stop that came meanwhile wins below, before anything is sent.
        let checked = bluez.preflight(call, deadline);
        let (answer, window) = {
            let mut st = stage.lock().unwrap_or_else(|p| p.into_inner());
            if *st == Stage::Stopped {
                return Err(STOPPED.into());
            }
            checked?;
            // The last time check and the send, under the lock: Stop sees
            // `Sent` only for a call that is on its way to BlueZ, and any
            // cancel it sends goes after it.
            std::thread::sleep(bluez.pause_before_send);
            let window = bluez.call_window(deadline).ok_or(TOO_SLOW)?;
            let answer = bluez.dispatch(&call.path, call.method(), deadline)?;
            *st = Stage::Sent;
            (answer, window)
        };
        let (r, cancelled) = bluez.finish(call, answer, window, deadline);
        let mut st = stage.lock().unwrap_or_else(|p| p.into_inner());
        if *st == Stage::Stopped {
            // Stopped while BlueZ worked. Undo only a call that succeeded:
            // a refused one (InProgress, AlreadyConnected) may be another
            // client's connection, and a timed-out one was cancelled already.
            if r.is_ok() {
                bluez.undo(call, deadline);
                *st = Stage::Undone;
            } else if cancelled {
                // An unanswered Connect, already cancelled and waited for.
                *st = Stage::Undone;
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
            let call = self.call.take(); // finished: nothing left to stop
            if matches!(r, Some(Ok("bluez-connect" | "bluez-disconnect"))) {
                self.changed = call.map(|c| c.alias);
            }
        }
        r
    }

    fn observed(&self) -> Option<serde_json::Value> {
        let alias = self.changed.as_ref()?;
        Some(serde_json::json!({ "device": alias }))
    }

    fn cancel(&mut self) -> Option<String> {
        let call = self.call.take()?;
        let was = std::mem::replace(
            &mut *self.stage.lock().unwrap_or_else(|p| p.into_inner()),
            Stage::Stopped,
        );
        match was {
            // Cancel a pending Connect now; the worker repeats it once
            // Connect answers, in case this overtook it.
            Stage::Sent => {
                let cancelled = self.bluez.cancel(&call, self.deadline);
                // Do not return (and let the client exit) before the worker
                // has repeated the cancel or undone the call: a Disconnect
                // is only reversed once BlueZ has answered it.
                // Everything the worker does ends by the deadline.
                let wait = self.deadline.saturating_duration_since(Instant::now()) + Duration::from_secs(1);
                let finished = match self.done.recv_timeout(wait) {
                    Ok(r) => {
                        self.result = Some(r);
                        true
                    }
                    // Still undoing: nothing confirms it.
                    Err(_) => {
                        self.bluez.mark_unconfirmed();
                        false
                    }
                };
                // And for the cancel itself, so a retry cannot find the
                // device still connected and then lose it to this cancel.
                // Its answer shows the link is down, unless the worker
                // undid the Connect: then the undo's answer counts, and
                // a cancel that failed before it does not. Answered with
                // NotConnected: the device was not connected. A Disconnect
                // has no cancel: the worker's watch and undo judge it.
                let confirmed = cancelled.is_some_and(|cancelled| {
                    match cancelled.recv_timeout(self.deadline.saturating_duration_since(Instant::now())) {
                        Ok(Ok(())) => true,
                        Ok(Err((_, err))) => not_connected(&err),
                        Err(_) => false,
                    }
                });
                // Only a finished worker has let go of the stage: one still
                // undoing holds it, and Stop must not wait for it here.
                let undone = finished && *self.stage.lock().unwrap_or_else(|p| p.into_inner()) == Stage::Undone;
                if call.connect && !confirmed && !undone {
                    self.bluez.mark_unconfirmed();
                }
            }
            // BlueZ answered but the session never took the result: undo a
            // call that succeeded, as if Stop had come a moment sooner.
            // The worker sends right after `Answered`, so this wait is brief.
            Stage::Answered => {
                match self.done.recv_timeout(Duration::from_secs(1)) {
                    Ok(Ok(_)) => self.bluez.undo(&call, self.deadline),
                    Ok(Err(_)) => {}
                    // The result never came: it may have succeeded, undone by no one.
                    Err(_) => self.bluez.mark_unconfirmed(),
                }
                self.result = Some(Err(STOPPED.into()));
            }
            Stage::Waiting | Stage::Stopped | Stage::Undone => return None,
        }
        self.bluez.was_unconfirmed().then(|| UNDO_UNCONFIRMED.to_string())
    }
}

impl Drop for Running {
    fn drop(&mut self) {
        self.cancel();
    }
}
