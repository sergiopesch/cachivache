//! The AT-SPI bus over zbus (Linux only): the registry's applications, the
//! pid behind each connection, and per-object Accessible, Component, Text,
//! Action and EditableText calls. The walk rules live in `atspi`.
//!
//! Never run on real Linux by its author: cross-checked from macOS; the Xvfb
//! end-to-end test exercises it against at-spi2-core and a GTK app.

use std::collections::HashMap;
use std::future::Future;
use std::pin::Pin;
use std::task::{Context, Poll};
use std::time::Duration;

use serde::Serialize;
use serde::de::DeserializeOwned;
use zbus::blocking::Connection;
use zbus::zvariant::{DynamicType, OwnedObjectPath, OwnedValue, Type, Value};

use crate::atspi::{NodeInfo, ObjRef, Source};

const REGISTRY: &str = "org.a11y.atspi.Registry";
const ROOT: &str = "/org/a11y/atspi/accessible/root";
const ACCESSIBLE: &str = "org.a11y.atspi.Accessible";
const COMPONENT: &str = "org.a11y.atspi.Component";
const TEXT: &str = "org.a11y.atspi.Text";
const EDITABLE: &str = "org.a11y.atspi.EditableText";
const ACTION: &str = "org.a11y.atspi.Action";
/// ATSPI_COORD_TYPE_SCREEN.
const COORD_SCREEN: u32 = 0;
/// A busy application must not stall the client.
const CALL_TIMEOUT: Duration = Duration::from_millis(1500);

fn e<E: std::fmt::Display>(err: E) -> String {
    format!("at-spi: {err}")
}

pub struct DbusSource {
    conn: Connection,
}

impl DbusSource {
    /// Connect to the accessibility bus (its address comes from the session
    /// bus), turning toolkit accessibility on for apps that wait for it.
    /// Called only for Private mode (an element table of the bound target);
    /// full-screen sessions never connect, so they never switch it on.
    pub fn connect() -> Result<DbusSource, String> {
        let session = Connection::session().map_err(e)?;
        // org.a11y.Status.IsEnabled = true: GTK4 and Qt only expose their
        // trees once an assistive technology is announced. Best effort.
        let _ = session.call_method(
            Some("org.a11y.Bus"),
            "/org/a11y/bus",
            Some("org.freedesktop.DBus.Properties"),
            "Set",
            &("org.a11y.Status", "IsEnabled", Value::from(true)),
        );
        let address: String = session
            .call_method(
                Some("org.a11y.Bus"),
                "/org/a11y/bus",
                Some("org.a11y.Bus"),
                "GetAddress",
                &(),
            )
            .map_err(e)?
            .body()
            .deserialize()
            .map_err(e)?;
        let conn = zbus::blocking::connection::Builder::address(address.as_str())
            .map_err(e)?
            .method_timeout(CALL_TIMEOUT)
            .build()
            .map_err(e)?;
        Ok(DbusSource { conn })
    }

    fn call<B, R>(&self, dest: &str, path: &str, iface: &str, method: &str, body: &B) -> Result<R, String>
    where
        B: Serialize + DynamicType,
        R: DeserializeOwned + Type,
    {
        self.conn
            .call_method(Some(dest), path, Some(iface), method, body)
            .map_err(e)?
            .body()
            .deserialize::<R>()
            .map_err(e)
    }

    fn prop<T>(&self, dest: &str, path: &str, iface: &str, name: &str) -> Result<T, String>
    where
        T: TryFrom<OwnedValue>,
        T::Error: std::fmt::Display,
    {
        let v: OwnedValue = self.call(dest, path, "org.freedesktop.DBus.Properties", "Get", &(iface, name))?;
        T::try_from(v).map_err(e)
    }

    /// Application names for `--private`, with each application's pid.
    pub fn app_names(&mut self) -> Vec<(u32, String)> {
        let mut out = Vec::new();
        for app in self.apps().unwrap_or_default() {
            if let (Some(pid), Some(name)) = (
                self.pid(&app.bus),
                self.prop::<String>(&app.bus, &app.path, ACCESSIBLE, "Name").ok(),
            ) {
                out.push((pid, name));
            }
        }
        out
    }
}

/// Wait for every future at once (a minimal `join_all`): the D-Bus calls
/// are all in flight together, so a batch costs about one round trip.
struct JoinAll<F: Future> {
    futs: Vec<Option<Pin<Box<F>>>>,
    out: Vec<Option<F::Output>>,
}

impl<F: Future> Future for JoinAll<F>
where
    F::Output: Unpin,
{
    type Output = Vec<F::Output>;
    fn poll(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Self::Output> {
        let this = self.get_mut();
        let mut pending = false;
        for (slot, out) in this.futs.iter_mut().zip(this.out.iter_mut()) {
            if let Some(f) = slot {
                match f.as_mut().poll(cx) {
                    Poll::Ready(v) => {
                        *out = Some(v);
                        *slot = None;
                    }
                    Poll::Pending => pending = true,
                }
            }
        }
        if pending {
            return Poll::Pending;
        }
        Poll::Ready(
            this.out
                .iter_mut()
                .map(|o| o.take().expect("polled after done"))
                .collect(),
        )
    }
}

fn join_all<F: Future>(futs: impl IntoIterator<Item = F>) -> JoinAll<F>
where
    F::Output: Unpin,
{
    let futs: Vec<_> = futs.into_iter().map(|f| Some(Box::pin(f))).collect();
    let out = futs.iter().map(|_| None).collect();
    JoinAll { futs, out }
}

/// Nodes per batch: 8 calls each, so 128 calls in flight. Measured on the
/// 300-button fixture: 8 nodes 62 ms, 16 nodes 58 ms, 32 nodes 66 ms, 512
/// nodes 385 ms (zbus matches every reply against every pending call).
const FETCH_CHUNK: usize = 16;

/// The calls `info` and `children` make for one node, in this order.
const NODE_CALLS: usize = 8;

type Reply<'a> = Pin<Box<dyn Future<Output = zbus::Result<zbus::Message>> + 'a>>;

fn node_calls<'a>(conn: &'a zbus::Connection, o: &'a ObjRef) -> [Reply<'a>; NODE_CALLS] {
    let (b, p) = (o.bus.as_str(), o.path.as_str());
    let props = "org.freedesktop.DBus.Properties";
    [
        Box::pin(conn.call_method(Some(b), p, Some(ACCESSIBLE), "GetInterfaces", &())),
        Box::pin(conn.call_method(Some(b), p, Some(COMPONENT), "GetExtents", &(COORD_SCREEN,))),
        Box::pin(conn.call_method(Some(b), p, Some(ACCESSIBLE), "GetRole", &())),
        Box::pin(conn.call_method(Some(b), p, Some(ACCESSIBLE), "GetRoleName", &())),
        Box::pin(conn.call_method(Some(b), p, Some(props), "Get", &(ACCESSIBLE, "Name"))),
        Box::pin(conn.call_method(Some(b), p, Some(props), "Get", &(ACCESSIBLE, "Description"))),
        Box::pin(conn.call_method(Some(b), p, Some(ACCESSIBLE), "GetState", &())),
        Box::pin(conn.call_method(Some(b), p, Some(ACCESSIBLE), "GetChildren", &())),
    ]
}

fn body<R: DeserializeOwned + Type>(r: &zbus::Result<zbus::Message>) -> Result<R, String> {
    match r {
        Ok(m) => m.body().deserialize::<R>().map_err(e),
        Err(err) => Err(e(err)),
    }
}

fn prop_string(r: &zbus::Result<zbus::Message>) -> Option<String> {
    String::try_from(body::<OwnedValue>(r).ok()?).ok()
}

/// One node from its replies, with the same results as `info` and `children`.
fn decode(r: &[zbus::Result<zbus::Message>]) -> (Result<NodeInfo, String>, Vec<ObjRef>) {
    let kids = body::<Vec<(String, OwnedObjectPath)>>(&r[7])
        .map(|kids| {
            kids.into_iter()
                .map(|(bus, path)| ObjRef {
                    bus,
                    path: path.as_str().to_string(),
                })
                .collect()
        })
        .unwrap_or_default();
    let info = (|| {
        let interfaces: Vec<String> = body(&r[0])?;
        let extents = if interfaces.iter().any(|i| i == COMPONENT) {
            body::<(i32, i32, i32, i32)>(&r[1])
                .ok()
                .map(|(x, y, w, h)| [x, y, w, h])
        } else {
            None
        };
        Ok(NodeInfo {
            role: body(&r[2])?,
            role_name: body(&r[3])?,
            name: prop_string(&r[4]).unwrap_or_default(),
            description: prop_string(&r[5]).unwrap_or_default(),
            states: body(&r[6])?,
            interfaces,
            extents,
        })
    })();
    (info, kids)
}

impl Source for DbusSource {
    fn batched(&self) -> bool {
        true
    }

    fn fetch(&mut self, objs: &[ObjRef]) -> Vec<(Result<NodeInfo, String>, Vec<ObjRef>)> {
        let conn = self.conn.inner();
        let mut out = Vec::with_capacity(objs.len());
        for chunk in objs.chunks(FETCH_CHUNK) {
            let replies = zbus::block_on(join_all(chunk.iter().flat_map(|o| node_calls(conn, o))));
            out.extend(replies.chunks(NODE_CALLS).map(decode));
        }
        out
    }

    fn apps(&mut self) -> Result<Vec<ObjRef>, String> {
        let kids: Vec<(String, OwnedObjectPath)> = self.call(REGISTRY, ROOT, ACCESSIBLE, "GetChildren", &())?;
        Ok(kids
            .into_iter()
            .map(|(bus, path)| ObjRef {
                bus,
                path: path.as_str().to_string(),
            })
            .collect())
    }

    fn pid(&mut self, bus: &str) -> Option<u32> {
        self.call(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "GetConnectionUnixProcessID",
            &(bus,),
        )
        .ok()
    }

    fn info(&mut self, o: &ObjRef) -> Result<NodeInfo, String> {
        let (b, p) = (o.bus.as_str(), o.path.as_str());
        let interfaces: Vec<String> = self.call(b, p, ACCESSIBLE, "GetInterfaces", &())?;
        let extents = if interfaces.iter().any(|i| i == COMPONENT) {
            self.call::<_, (i32, i32, i32, i32)>(b, p, COMPONENT, "GetExtents", &(COORD_SCREEN,))
                .ok()
                .map(|(x, y, w, h)| [x, y, w, h])
        } else {
            None
        };
        Ok(NodeInfo {
            role: self.call(b, p, ACCESSIBLE, "GetRole", &())?,
            role_name: self.call(b, p, ACCESSIBLE, "GetRoleName", &())?,
            name: self.prop(b, p, ACCESSIBLE, "Name").unwrap_or_default(),
            description: self.prop(b, p, ACCESSIBLE, "Description").unwrap_or_default(),
            states: self.call(b, p, ACCESSIBLE, "GetState", &())?,
            interfaces,
            extents,
        })
    }

    fn children(&mut self, o: &ObjRef) -> Result<Vec<ObjRef>, String> {
        let kids: Vec<(String, OwnedObjectPath)> = self.call(&o.bus, &o.path, ACCESSIBLE, "GetChildren", &())?;
        Ok(kids
            .into_iter()
            .map(|(bus, path)| ObjRef {
                bus,
                path: path.as_str().to_string(),
            })
            .collect())
    }

    fn text(&mut self, o: &ObjRef, max: i32) -> Option<String> {
        self.call(&o.bus, &o.path, TEXT, "GetText", &(0i32, max)).ok()
    }

    fn do_action(&mut self, o: &ObjRef, preferred: &[&str]) -> Result<(), String> {
        let actions: Vec<(String, String, String)> = self.call(&o.bus, &o.path, ACTION, "GetActions", &())?;
        if actions.is_empty() {
            return Err("bad_command: the element has no action".into());
        }
        let names: HashMap<String, i32> = actions
            .iter()
            .enumerate()
            .map(|(i, a)| (a.0.to_lowercase(), i as i32))
            .collect();
        // Only a known press-like action: the first action of an unknown
        // element could do anything (delete, expand, open a menu).
        let index = preferred
            .iter()
            .find_map(|p| names.get(*p).copied())
            .ok_or("bad_command: the element has no press action (click, press, activate, toggle, jump or open)")?;
        let ok: bool = self.call(&o.bus, &o.path, ACTION, "DoAction", &(index,))?;
        if ok {
            Ok(())
        } else {
            Err("bad_command: the action was refused".into())
        }
    }

    fn grab_focus(&mut self, o: &ObjRef) -> Result<(), String> {
        let ok: bool = self.call(&o.bus, &o.path, COMPONENT, "GrabFocus", &())?;
        if ok {
            Ok(())
        } else {
            Err("bad_command: focus was refused".into())
        }
    }

    fn insert_text(&mut self, o: &ObjRef, text: &str) -> Result<(), String> {
        let caret: i32 = self.prop(&o.bus, &o.path, TEXT, "CaretOffset").unwrap_or(-1);
        let position = if caret >= 0 {
            caret
        } else {
            self.prop(&o.bus, &o.path, TEXT, "CharacterCount").unwrap_or(0)
        };
        let length = text.chars().count() as i32;
        let ok: bool = self.call(&o.bus, &o.path, EDITABLE, "InsertText", &(position, text, length))?;
        if ok {
            Ok(())
        } else {
            Err("bad_command: the field refused the text".into())
        }
    }
}
