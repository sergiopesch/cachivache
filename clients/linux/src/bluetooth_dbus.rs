//! Bluetooth over BlueZ's D-Bus API (`org.bluez` on the system bus):
//! list devices, then `Device1.Connect` or `Device1.Disconnect` on the one
//! `bluetooth::pick` chose. Never pairs, trusts or powers the adapter on.

use std::collections::HashMap;
use std::time::Duration;

use zbus::blocking::Connection;
use zbus::zvariant::{OwnedObjectPath, OwnedValue};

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
}

impl Bluez {
    /// The system bus, where BlueZ lives.
    pub fn system() -> Result<Bluez, String> {
        let conn = zbus::blocking::connection::Builder::system()
            .map_err(e)?
            .method_timeout(CALL_TIMEOUT)
            .build()
            .map_err(e)?;
        Ok(Bluez { conn })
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
        Ok(Bluez { conn })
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

    /// Connect or disconnect the paired device `asked` names.
    pub fn set(&self, connect: bool, asked: &str) -> Result<&'static str, String> {
        let (devices, powered) = self.devices()?;
        let device = bluetooth::pick(&devices, asked)?;
        if device.connected == connect {
            return Ok(if connect {
                "bluez-already-connected"
            } else {
                "bluez-already-disconnected"
            });
        }
        if connect && !powered {
            return Err("bluetooth_off: Bluetooth is turned off".into());
        }
        let method = if connect { "Connect" } else { "Disconnect" };
        let call = |method: &str| {
            self.conn.call_method(
                Some("org.bluez"),
                device.path.as_str(),
                Some("org.bluez.Device1"),
                method,
                &(),
            )
        };
        if let Err(err) = call(method) {
            if connect && timed_out(&err) {
                // Our Connect may still be in progress inside BlueZ and would
                // connect after we reported failure (or after Stop). BlueZ
                // documents Disconnect as cancelling a pending Connect. Only
                // for our own timeout: an error BlueZ answered (InProgress,
                // AlreadyConnected...) may be another client's connection.
                let _ = call("Disconnect");
            }
            return Err(format!("bluetooth_failed: {method} {:?}: {err}", device.alias));
        }
        Ok(if connect { "bluez-connect" } else { "bluez-disconnect" })
    }
}
