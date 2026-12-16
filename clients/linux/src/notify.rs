//! Show a request's answer as a desktop notification (ADR 0003: results are
//! shown, never spoken). Uses org.freedesktop.Notifications on the session
//! bus under Cachivache's app id. Best effort: a missing notification server
//! only costs the popup; the answer is still printed in the terminal.

/// What a finished request should show: the answer lines (`say: …`) the
/// runner printed, with the heard request as the title. None: nothing to show.
pub fn from_output(lines: &[String]) -> Option<(String, String)> {
    let said: Vec<&str> = lines
        .iter()
        .filter_map(|l| l.strip_prefix("say: "))
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .collect();
    if said.is_empty() {
        return None;
    }
    let heard = lines
        .iter()
        .find_map(|l| l.strip_prefix("heard: "))
        .map(|h| h.trim().chars().take(80).collect::<String>())
        .filter(|h| !h.is_empty())
        .unwrap_or_else(|| "Cachivache".into());
    let body: String = said.join("\n").chars().take(1000).collect();
    Some((heard, body))
}

/// Pop up `body` under `title`; returns the notification id (for [`close`]).
/// Errors are returned for the caller to print.
#[cfg(target_os = "linux")]
pub fn show(title: &str, body: &str) -> Result<u32, String> {
    use std::collections::HashMap;
    use zbus::zvariant::Value;

    let conn = zbus::blocking::Connection::session().map_err(|e| format!("session bus: {e}"))?;
    let mut hints: HashMap<&str, Value> = HashMap::new();
    hints.insert("desktop-entry", Value::from(crate::portal_dbus::APP_ID));
    // Plain text: the server must not read markup from a web snippet.
    let body = body.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;");
    let reply = conn
        .call_method(
            Some("org.freedesktop.Notifications"),
            "/org/freedesktop/Notifications",
            Some("org.freedesktop.Notifications"),
            "Notify",
            &(
                "Cachivache",
                0u32,
                "",
                title,
                body.as_str(),
                Vec::<&str>::new(),
                hints,
                8_000i32,
            ),
        )
        .map_err(|e| format!("notification: {e}"))?;
    reply
        .body()
        .deserialize::<u32>()
        .map_err(|e| format!("notification: {e}"))
}

/// Take an earlier answer off the screen before the next request, so its
/// text is never in a frame sent to a hosted planner. Best effort.
#[cfg(target_os = "linux")]
pub fn close(id: u32) {
    if let Ok(conn) = zbus::blocking::Connection::session() {
        let _ = conn.call_method(
            Some("org.freedesktop.Notifications"),
            "/org/freedesktop/Notifications",
            Some("org.freedesktop.Notifications"),
            "CloseNotification",
            &(id,),
        );
    }
}

#[cfg(not(target_os = "linux"))]
pub fn close(_id: u32) {}

#[cfg(not(target_os = "linux"))]
pub fn show(_title: &str, _body: &str) -> Result<u32, String> {
    Err("notifications are Linux only".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn s(v: &[&str]) -> Vec<String> {
        v.iter().map(|x| x.to_string()).collect()
    }

    #[test]
    fn only_answers_make_a_notification() {
        assert_eq!(from_output(&s(&["heard: open the calculator", "c1 ok=true "])), None);
        assert_eq!(
            from_output(&s(&["heard: what's the weather in London", "say: 12°C and cloudy."])),
            Some(("what's the weather in London".into(), "12°C and cloudy.".into()))
        );
        assert_eq!(
            from_output(&s(&["say: a", "say:  ", "say: b"])),
            Some(("Cachivache".into(), "a\nb".into()))
        );
    }
}
