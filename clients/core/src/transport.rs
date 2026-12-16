//! The WebSocket to the brain, and an in-memory pair for tests.
//!
//! The skeleton speaks plain `ws://` to a brain on this machine only
//! (127.0.0.1, ::1 or localhost). A remote brain over `wss://` is a later,
//! opt-in step.

use std::io::ErrorKind;
use std::net::{SocketAddr, TcpStream, ToSocketAddrs};
use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender, channel};
use std::time::Duration;

use tungstenite::{Message, WebSocket};

use crate::protocol::SESSION_PATH;

#[derive(Debug, Clone, PartialEq)]
pub enum Incoming {
    Text(String),
    Binary(Vec<u8>),
    Closed,
}

pub trait Transport {
    fn send_text(&mut self, text: String) -> Result<(), String>;
    fn send_binary(&mut self, bytes: Vec<u8>) -> Result<(), String>;
    /// None when nothing arrived within `timeout`.
    fn recv(&mut self, timeout: Duration) -> Result<Option<Incoming>, String>;
}

/// Parse `ws://HOST:PORT/v1/session` and refuse anything that is not loopback.
pub fn loopback_addr(url: &str) -> Result<SocketAddr, String> {
    let rest = url
        .strip_prefix("ws://")
        .ok_or("only ws:// to a local brain is supported")?;
    let (authority, path) = rest
        .split_once('/')
        .map(|(a, p)| (a, format!("/{p}")))
        .unwrap_or((rest, String::new()));
    if path != SESSION_PATH {
        return Err(format!("brain URL must end in {SESSION_PATH}"));
    }
    if authority.contains('@') {
        return Err("no credentials in the brain URL".into());
    }
    let addrs: Vec<SocketAddr> = authority
        .to_socket_addrs()
        .map_err(|e| format!("bad brain address: {e}"))?
        .collect();
    let addr = addrs.first().copied().ok_or("bad brain address")?;
    if !addrs.iter().all(|a| a.ip().is_loopback()) {
        return Err("the brain must be on this machine (loopback)".into());
    }
    Ok(addr)
}

/// A write the brain does not take within this fails instead of blocking,
/// so a stalled brain cannot hold the client (and its Stop checks) up.
pub const WRITE_TIMEOUT: Duration = Duration::from_secs(1);

pub struct WsTransport {
    ws: WebSocket<TcpStream>,
}

/// Handshake header that marks a session as started by cachivache's desktop
/// launch (ADR 0004): the brain lets only such sessions publish stage cards.
pub const LAUNCH_HEADER: &str = "x-cachivache-launch"; // lowercase: HeaderName::from_static needs it
/// File holding the per-launch token, set by the desktop app for brain and client.
pub const LAUNCH_TOKEN_ENV: &str = "FREEFALL_STAGE_TOKEN_FILE";

/// The per-launch token from `path`, or None when the file is missing, is not
/// a private regular file of this user, or does not hold 64 hex digits. The
/// client then connects without the header and simply cannot publish cards.
pub fn read_launch_token(path: &std::path::Path) -> Option<String> {
    #[cfg(unix)]
    {
        use std::io::Read;
        use std::os::unix::fs::MetadataExt;
        // Never follow a link: check the path itself, then make sure the file
        // opened is that same file (same device and inode).
        let link = std::fs::symlink_metadata(path).ok()?;
        if !link.file_type().is_file() {
            return None;
        }
        let mut f = std::fs::File::open(path).ok()?;
        let meta = f.metadata().ok()?;
        // This process's user id, without unsafe code: /proc/self belongs to it.
        let uid = std::fs::metadata("/proc/self").ok()?.uid();
        if meta.dev() != link.dev() || meta.ino() != link.ino() || meta.uid() != uid || meta.mode() & 0o077 != 0 {
            return None;
        }
        let mut raw = String::new();
        f.by_ref().take(256).read_to_string(&mut raw).ok()?;
        let token = raw.trim();
        (token.len() == 64 && token.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))).then(|| token.to_string())
    }
    #[cfg(not(unix))]
    {
        let _ = path;
        None
    }
}

/// The launch token named by `FREEFALL_STAGE_TOKEN_FILE`, if any.
pub fn launch_token_from_env() -> Option<String> {
    let path = std::env::var_os(LAUNCH_TOKEN_ENV)?;
    read_launch_token(std::path::Path::new(&path))
}

impl WsTransport {
    pub fn connect(url: &str, timeout: Duration) -> Result<Self, String> {
        Self::connect_with(url, timeout, None)
    }

    /// Connect, adding the launch header when a token is given. The
    /// `/v1/session` messages are unchanged.
    pub fn connect_with(url: &str, timeout: Duration, launch: Option<&str>) -> Result<Self, String> {
        let addr = loopback_addr(url)?;
        let stream = TcpStream::connect_timeout(&addr, timeout).map_err(|e| format!("cannot reach the brain: {e}"))?;
        stream.set_nodelay(true).ok();
        stream.set_read_timeout(Some(timeout)).map_err(|e| e.to_string())?;
        stream
            .set_write_timeout(Some(WRITE_TIMEOUT))
            .map_err(|e| e.to_string())?;
        use tungstenite::client::IntoClientRequest;
        let mut request = url.into_client_request().map_err(|e| format!("bad brain URL: {e}"))?;
        if let Some(token) = launch {
            let value = token.parse().map_err(|_| "bad launch token".to_string())?;
            request.headers_mut().insert(LAUNCH_HEADER, value);
        }
        let (ws, _resp) = tungstenite::client::client(request, stream).map_err(|e| format!("handshake failed: {e}"))?;
        Ok(WsTransport { ws })
    }
}

impl Transport for WsTransport {
    fn send_text(&mut self, text: String) -> Result<(), String> {
        self.ws.send(Message::text(text)).map_err(|e| e.to_string())
    }
    fn send_binary(&mut self, bytes: Vec<u8>) -> Result<(), String> {
        self.ws.send(Message::binary(bytes)).map_err(|e| e.to_string())
    }
    fn recv(&mut self, timeout: Duration) -> Result<Option<Incoming>, String> {
        self.ws
            .get_mut()
            .set_read_timeout(Some(timeout.max(Duration::from_millis(1))))
            .map_err(|e| e.to_string())?;
        loop {
            return match self.ws.read() {
                Ok(Message::Text(t)) => Ok(Some(Incoming::Text(t.as_str().to_string()))),
                Ok(Message::Binary(b)) => Ok(Some(Incoming::Binary(b.to_vec()))),
                Ok(Message::Close(_)) => Ok(Some(Incoming::Closed)),
                Ok(_) => continue, // ping/pong: tungstenite answers on the next write
                Err(tungstenite::Error::Io(e)) if matches!(e.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut) => {
                    Ok(None)
                }
                Err(tungstenite::Error::ConnectionClosed | tungstenite::Error::AlreadyClosed) => {
                    Ok(Some(Incoming::Closed))
                }
                Err(e) => Err(e.to_string()),
            };
        }
    }
}

/// One end of an in-memory connection.
pub struct MemTransport {
    tx: Sender<Incoming>,
    rx: Receiver<Incoming>,
}

/// (client end, brain end).
pub fn mem_pair() -> (MemTransport, MemTransport) {
    let (a_tx, a_rx) = channel();
    let (b_tx, b_rx) = channel();
    (MemTransport { tx: a_tx, rx: b_rx }, MemTransport { tx: b_tx, rx: a_rx })
}

impl Transport for MemTransport {
    fn send_text(&mut self, text: String) -> Result<(), String> {
        self.tx.send(Incoming::Text(text)).map_err(|_| "peer gone".into())
    }
    fn send_binary(&mut self, bytes: Vec<u8>) -> Result<(), String> {
        self.tx.send(Incoming::Binary(bytes)).map_err(|_| "peer gone".into())
    }
    fn recv(&mut self, timeout: Duration) -> Result<Option<Incoming>, String> {
        match self.rx.recv_timeout(timeout) {
            Ok(m) => Ok(Some(m)),
            Err(RecvTimeoutError::Timeout) => Ok(None),
            Err(RecvTimeoutError::Disconnected) => Ok(Some(Incoming::Closed)),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_brain_that_stops_reading_fails_writes_instead_of_blocking() {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let server = std::thread::spawn(move || {
            let (stream, _) = listener.accept().unwrap();
            let ws = tungstenite::accept(stream).unwrap();
            std::thread::sleep(Duration::from_secs(10)); // never reads again
            drop(ws);
        });
        let url = format!("ws://127.0.0.1:{port}/v1/session");
        let mut t = WsTransport::connect(&url, Duration::from_secs(2)).unwrap();
        let start = std::time::Instant::now();
        let err = loop {
            if let Err(e) = t.send_binary(vec![0; 1 << 20]) {
                break e;
            }
            assert!(start.elapsed() < Duration::from_secs(8), "a write blocked");
        };
        // Failed by its own timeout, not because the peer closed at 10 s.
        assert!(
            start.elapsed() < Duration::from_secs(8),
            "a write blocked until the peer closed"
        );
        assert!(!err.is_empty());
        drop(t);
        drop(server); // detached: it ends when its sleep does
    }

    #[cfg(unix)]
    #[test]
    fn launch_token_file_must_be_private_and_well_formed() {
        use std::os::unix::fs::PermissionsExt;
        let dir = std::env::temp_dir().join(format!("cv-launch-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let f = dir.join("token");
        let token = "ab".repeat(32);
        assert_eq!(read_launch_token(&f), None); // missing
        std::fs::write(&f, &token).unwrap();
        std::fs::set_permissions(&f, std::fs::Permissions::from_mode(0o644)).unwrap();
        assert_eq!(read_launch_token(&f), None); // readable by others
        std::fs::set_permissions(&f, std::fs::Permissions::from_mode(0o600)).unwrap();
        assert_eq!(read_launch_token(&f).as_deref(), Some(token.as_str()));
        let link = dir.join("link");
        std::os::unix::fs::symlink(&f, &link).unwrap();
        assert_eq!(read_launch_token(&link), None); // never follow a link
        std::fs::write(&f, "short").unwrap();
        assert_eq!(read_launch_token(&f), None);
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn the_launch_header_reaches_the_brain_only_when_given() {
        for launch in [Some("cd".repeat(32)), None] {
            let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
            let port = listener.local_addr().unwrap().port();
            let server = std::thread::spawn(move || {
                let (stream, _) = listener.accept().unwrap();
                let mut seen = None;
                let _ws = tungstenite::accept_hdr(stream, |req: &tungstenite::handshake::server::Request, resp| {
                    seen = req
                        .headers()
                        .get(LAUNCH_HEADER)
                        .map(|v| v.to_str().unwrap().to_string());
                    Ok(resp)
                })
                .unwrap();
                seen
            });
            let url = format!("ws://127.0.0.1:{port}/v1/session");
            let t = WsTransport::connect_with(&url, Duration::from_secs(2), launch.as_deref()).unwrap();
            assert_eq!(server.join().unwrap(), launch);
            drop(t);
        }
    }

    #[test]
    fn only_loopback_brains() {
        assert!(loopback_addr("ws://127.0.0.1:8765/v1/session").is_ok());
        assert!(loopback_addr("ws://[::1]:8765/v1/session").is_ok());
        assert!(loopback_addr("ws://10.0.0.2:8765/v1/session").is_err());
        assert!(loopback_addr("ws://8.8.8.8:80/v1/session").is_err());
        assert!(loopback_addr("wss://127.0.0.1:8765/v1/session").is_err());
        assert!(loopback_addr("ws://127.0.0.1:8765/other").is_err());
        let with_credentials = format!("ws://user{}127.0.0.1:8765/v1/session", '@');
        assert!(loopback_addr(&with_credentials).is_err());
    }
}
