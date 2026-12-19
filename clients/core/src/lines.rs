//! The command lines the brain sends in `computer.commands`, the same grammar
//! as the Python and Swift parsers:
//!
//! ```text
//! move X Y            click X Y [left|right|middle] [xN]    double X Y
//! drag X1 Y1 X2 Y2    scroll X Y DX DY                       type "text"
//! press KEY[+KEY]     hold KEY | release KEY                 wait MS
//! press #N            type #N "text"                         focus #N
//! open "App or folder"
//! volume N | volume +N | volume -N | volume mute | volume unmute
//! volume output "Device"
//! bluetooth connect "Device" | bluetooth disconnect "Device"
//! wifi on | wifi off | wifi connect "Network" | wifi disconnect
//! media play | media pause | media toggle | media next | media previous
//! media open "spotify:playlist:ID"
//! inspect/say/done/note/task/point ...   (no input: acknowledged as noop)
//! ```
//!
//! The brain strips bullets, backticks and `click(...)` brackets, then sends
//! most lines as the model wrote them: `hotkey ctrl+t`, `click 10, 20` and
//! `type hello` arrive like that and must mean here what the brain checked.
//! Element lines always arrive in the form above.
//!
//! TODO(draw): drawing on screen (box, circle, arrow, step, label, card, pen,
//! marker, erase, clear, answer; `x-draw` in protocol/freefall-protocol.v1.json
//! and docs/draw.md) is not implemented on Windows and Linux yet. These clients
//! do not send the `draw` capability, so the brain sends them only `point` and
//! the v1 ink lines; an overlay per display, the checks and `draw.event` come later.

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Button {
    Left,
    Right,
    Middle,
}

#[derive(Debug, Clone, PartialEq)]
pub enum Line {
    Move {
        x: i64,
        y: i64,
    },
    Click {
        x: i64,
        y: i64,
        button: Button,
        count: u32,
    },
    Double {
        x: i64,
        y: i64,
    },
    Drag {
        x1: i64,
        y1: i64,
        x2: i64,
        y2: i64,
    },
    Scroll {
        x: i64,
        y: i64,
        dx: i64,
        dy: i64,
    },
    Type {
        text: String,
    },
    Press {
        keys: Vec<String>,
    },
    Hold {
        key: String,
    },
    Release {
        key: String,
    },
    Wait {
        ms: u64,
    },
    PressElement {
        n: u32,
    },
    TypeElement {
        n: u32,
        text: String,
    },
    FocusElement {
        n: u32,
    },
    /// Open or bring forward an app, or open a folder, by name. Posts no input
    /// events, but it acts.
    Open {
        target: String,
    },
    /// Ask a running app to quit, all of its windows, by name. Posts no
    /// input events, but it acts.
    Quit {
        target: String,
    },
    /// Minimise the shown windows of a running app, by name. Nothing is
    /// closed; the app comes back from the dock. Posts no input events, but
    /// it acts.
    Minimise {
        target: String,
    },
    /// The default audio output's volume. Posts no input events, but it acts.
    Volume {
        change: Volume,
    },
    /// Connect or disconnect an already paired Bluetooth device by name.
    /// Posts no input events, but it acts. Never pairs.
    Bluetooth {
        connect: bool,
        device: String,
    },
    /// Wi-Fi on or off, or join or leave a saved network. Posts no input
    /// events, but it acts. Never creates a connection or asks for a password.
    Wifi {
        op: Wifi,
    },
    /// The music app (Spotify) over MPRIS: play, pause, skip, or play one
    /// Spotify item. Posts no input events, but it acts.
    Media {
        op: Media,
    },
    /// say, done, note, task, inspect, point: nothing is posted.
    NoInput {
        verb: String,
    },
}

pub const MAX_TYPE_CHARS: usize = 2_000;
pub const MAX_WAIT_MS: u64 = 10_000;
pub const MAX_OPEN_CHARS: usize = 200;
pub const MAX_DEVICE_CHARS: usize = 100;

/// A `volume` line: a percent, a step in percent points, mute, or the
/// output device to make the default.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Volume {
    /// 0-100.
    Set(u8),
    /// -100..=100, never 0.
    Step(i8),
    Mute(bool),
    /// Make this output the default, by name or kind ("headphones").
    Output(String),
}

impl std::fmt::Display for Volume {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Volume::Set(n) => write!(f, "volume {n}"),
            Volume::Step(n) => write!(f, "volume {n:+}"),
            Volume::Mute(true) => write!(f, "volume mute"),
            Volume::Mute(false) => write!(f, "volume unmute"),
            Volume::Output(name) => write!(f, "volume output {name:?}"),
        }
    }
}

/// A `wifi` line.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Wifi {
    /// Turn the Wi-Fi radio on (true) or off.
    Radio(bool),
    /// Join a saved Wi-Fi connection by name.
    Connect(String),
    /// Leave the active Wi-Fi connection.
    Disconnect,
}

impl std::fmt::Display for Wifi {
    /// The line without the network name (dry-run plans leave names out).
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            Wifi::Radio(true) => "wifi on",
            Wifi::Radio(false) => "wifi off",
            Wifi::Connect(_) => "wifi connect",
            Wifi::Disconnect => "wifi disconnect",
        })
    }
}

fn wifi(rest: &str) -> Result<Wifi, String> {
    let bad = || "wifi needs on, off, disconnect or connect \"Network\"".to_string();
    let arg = rest.trim();
    let (sub, name) = arg.split_once(char::is_whitespace).unwrap_or((arg, ""));
    match sub.to_ascii_lowercase().as_str() {
        "on" if name.trim().is_empty() => Ok(Wifi::Radio(true)),
        "off" if name.trim().is_empty() => Ok(Wifi::Radio(false)),
        "disconnect" if name.trim().is_empty() => Ok(Wifi::Disconnect),
        "connect" => {
            let network = unquote(name)?;
            if network.trim().is_empty()
                || network.chars().count() > MAX_DEVICE_CHARS
                || network.chars().any(char::is_control)
            {
                return Err("wifi connect needs a network name".into());
            }
            Ok(Wifi::Connect(network))
        }
        _ => Err(bad()),
    }
}

/// A `media` line.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Media {
    Play,
    Pause,
    Toggle,
    Next,
    Previous,
    /// A Spotify URI: `spotify:<kind>:<22 base62 chars>`, nothing else.
    Open(String),
    /// Read what is playing (title, artists, album, cover, link); changes nothing.
    Now,
}

impl std::fmt::Display for Media {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Media::Play => f.write_str("media play"),
            Media::Pause => f.write_str("media pause"),
            Media::Toggle => f.write_str("media toggle"),
            Media::Next => f.write_str("media next"),
            Media::Previous => f.write_str("media previous"),
            Media::Open(_) => f.write_str("media open"),
            Media::Now => f.write_str("media now"),
        }
    }
}

/// `spotify:track:…` and the other playable kinds, with a 22-char base62 ID.
pub fn spotify_uri_ok(uri: &str) -> bool {
    let mut parts = uri.split(':');
    let (Some("spotify"), Some(kind), Some(id), None) = (parts.next(), parts.next(), parts.next(), parts.next()) else {
        return false;
    };
    matches!(kind, "track" | "album" | "playlist" | "artist" | "show" | "episode")
        && id.len() == 22
        && id.bytes().all(|b| b.is_ascii_alphanumeric())
}

fn media(rest: &str) -> Result<Media, String> {
    let bad = || "media needs play, pause, toggle, next, previous, now or open \"spotify:…\"".to_string();
    let arg = rest.trim();
    let (sub, tail) = arg.split_once(char::is_whitespace).unwrap_or((arg, ""));
    let none = tail.trim().is_empty();
    match sub.to_ascii_lowercase().as_str() {
        "play" if none => Ok(Media::Play),
        "pause" if none => Ok(Media::Pause),
        "toggle" if none => Ok(Media::Toggle),
        "next" if none => Ok(Media::Next),
        "previous" if none => Ok(Media::Previous),
        "now" if none => Ok(Media::Now),
        "open" => {
            let uri = unquote(tail)?;
            if !spotify_uri_ok(&uri) {
                return Err("media open needs a Spotify URI".into());
            }
            Ok(Media::Open(uri))
        }
        _ => Err(bad()),
    }
}

/// `30`, `30%`, `+10`, `-10`, `mute`, `unmute`, `output "Device"` (the
/// brain's grammar).
fn volume(rest: &str) -> Result<Volume, String> {
    let bad = || "volume needs a percent 0-100, a step +N or -N, mute, unmute or output \"Device\"".to_string();
    let arg = rest.trim();
    let (sub, name) = arg.split_once(char::is_whitespace).unwrap_or((arg, ""));
    if sub.eq_ignore_ascii_case("output") {
        let device = unquote(name)?;
        if device.trim().is_empty() || device.chars().count() > MAX_DEVICE_CHARS || device.chars().any(char::is_control)
        {
            return Err("volume output needs a device name".into());
        }
        return Ok(Volume::Output(device));
    }
    match arg.to_ascii_lowercase().as_str() {
        "mute" => return Ok(Volume::Mute(true)),
        "unmute" => return Ok(Volume::Mute(false)),
        _ => {}
    }
    let digits = arg.strip_suffix('%').unwrap_or(arg).trim_end();
    let (sign, digits) = match digits.as_bytes().first() {
        Some(b'+') => (Some(1), &digits[1..]),
        Some(b'-') => (Some(-1), &digits[1..]),
        _ => (None, digits),
    };
    if digits.is_empty() || digits.len() > 3 || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return Err(bad());
    }
    let n: i32 = digits.parse().map_err(|_| bad())?;
    match sign {
        Some(s) if (1..=100).contains(&n) => Ok(Volume::Step((s * n) as i8)),
        Some(_) => Err("volume step must be 1-100".into()),
        None if n <= 100 => Ok(Volume::Set(n as u8)),
        None => Err("volume must be 0-100".into()),
    }
}

impl Line {
    pub fn is_element(&self) -> bool {
        matches!(
            self,
            Line::PressElement { .. } | Line::TypeElement { .. } | Line::FocusElement { .. }
        )
    }
    /// The frame-pixel point a pointer line acts on (first point for drag).
    pub fn point(&self) -> Option<(i64, i64)> {
        match *self {
            Line::Move { x, y } | Line::Click { x, y, .. } | Line::Double { x, y } | Line::Scroll { x, y, .. } => {
                Some((x, y))
            }
            Line::Drag { x1, y1, .. } => Some((x1, y1)),
            _ => None,
        }
    }
    /// A system action (open an app, volume, Bluetooth, Wi-Fi): it acts on
    /// the computer, not inside an app, so it needs no target app. Stop
    /// still undoes it.
    pub fn is_system(&self) -> bool {
        matches!(
            self,
            Line::Open { .. }
                | Line::Quit { .. }
                | Line::Minimise { .. }
                | Line::Volume { .. }
                | Line::Bluetooth { .. }
                | Line::Wifi { .. }
                | Line::Media { .. }
        )
    }
    pub fn posts_input(&self) -> bool {
        !matches!(self, Line::NoInput { .. } | Line::Wait { .. })
    }
}

/// Arguments, separated by spaces or commas.
fn tokens(rest: &str) -> impl Iterator<Item = &str> {
    rest.split(|c: char| c.is_whitespace() || c == ',')
        .filter(|t| !t.is_empty())
}

/// A whole or decimal number in the i32 range, rounded half to even like the
/// Python and Swift parsers. No exponents.
fn int(tok: Option<&str>) -> Result<i64, String> {
    let t = tok.ok_or("missing number")?;
    let unsigned = t.strip_prefix('-').unwrap_or(t);
    let (whole, part) = unsigned.split_once('.').unwrap_or((unsigned, "0"));
    if [whole, part]
        .iter()
        .any(|s| s.is_empty() || !s.bytes().all(|b| b.is_ascii_digit()))
    {
        return Err("not a number".into());
    }
    let v = t.parse::<f64>().map_err(|_| "not a number")?;
    if !(i32::MIN as f64..=i32::MAX as f64).contains(&v) {
        return Err("number out of range".into());
    }
    Ok(v.round_ties_even() as i64)
}

/// `#N` and what follows it.
fn element_id(rest: &str) -> Result<(u32, &str), String> {
    let digits = rest.strip_prefix('#').ok_or("missing #N")?;
    let end = digits.find(|c: char| !c.is_ascii_digit()).unwrap_or(digits.len());
    let (n, tail) = digits.split_at(end);
    match n.parse::<u32>() {
        Ok(n) if (1..=100_000).contains(&n) && !tail.starts_with(is_word) => Ok((n, tail.trim())),
        _ => Err("bad element id".into()),
    }
}

fn is_word(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}

fn is_quoted(s: &str) -> bool {
    s.len() >= 2 && s.starts_with(['"', '\'']) && s.chars().next() == s.chars().last()
}

/// The text of a line: quoted (`"` or `'`, with `\\ \" \' \n \t` escapes) or as
/// written. An unknown escape stays as it is, so the client types exactly the
/// text the brain checked.
fn unquote(s: &str) -> Result<String, String> {
    let s = s.trim();
    let Some(quote) = s.chars().next().filter(|c| matches!(c, '"' | '\'')) else {
        return Ok(s.into());
    };
    let mut escaped = false;
    let closed = s[1..].chars().any(|c| {
        let end = !escaped && c == quote;
        escaped = !escaped && c == '\\';
        end
    });
    if !closed {
        return Err("unterminated string".into());
    }
    if !is_quoted(s) {
        return Ok(s.into());
    }
    let mut out = String::new();
    let mut chars = s[1..s.len() - 1].chars();
    while let Some(c) = chars.next() {
        if c != '\\' {
            out.push(c);
            continue;
        }
        match chars.next() {
            Some('n') => out.push('\n'),
            Some('t') => out.push('\t'),
            Some(c @ ('"' | '\'' | '\\')) => out.push(c),
            Some(c) => out.extend(['\\', c]),
            None => out.push('\\'),
        }
    }
    Ok(out)
}

fn typed(text: String) -> Result<String, String> {
    match text.chars().count() {
        0 => Err("type needs text".into()),
        n if n > MAX_TYPE_CHARS => Err("text too long".into()),
        _ => Ok(text),
    }
}

/// `cmd+shift+t`, `ctrl + t`, `cmd++` (cmd and "+").
fn combo(rest: &str) -> Result<Vec<String>, String> {
    if !rest.contains('+') {
        return Ok(vec![tokens(rest).next().ok_or("missing key")?.to_ascii_lowercase()]);
    }
    let text = rest.split_whitespace().collect::<String>().to_ascii_lowercase();
    let mut keys: Vec<String> = text.split('+').map(String::from).collect();
    if text.ends_with("++") {
        keys.truncate(keys.len() - 2);
        keys.push("+".into());
    }
    if keys.iter().any(String::is_empty) {
        return Err("empty key in combo".into());
    }
    Ok(keys)
}

/// Other names the brain accepts for a verb and sends on unchanged.
fn canonical(verb: &str) -> &str {
    match verb {
        "doubleclick" | "double_click" | "dblclick" => "double",
        "rightclick" | "right_click" => "click",
        "mouse_move" | "hover" => "move",
        "key" | "hotkey" | "keypress" => "press",
        "sleep" => "wait",
        "finish" => "done",
        "write" => "type",
        v => v,
    }
}

pub fn parse(line: &str) -> Result<Line, String> {
    let line = line.trim();
    let end = line
        .find(|c: char| !(c.is_ascii_alphabetic() || c == '_'))
        .unwrap_or(line.len());
    let (word, rest) = line.split_at(end);
    if rest.starts_with(is_word) {
        return Err(format!(
            "unknown verb {}",
            line.split_whitespace().next().unwrap_or_default()
        ));
    }
    let word = word.to_ascii_lowercase();
    let right = matches!(word.as_str(), "rightclick" | "right_click");
    let verb = canonical(&word);
    let rest = rest.trim();
    if verb == "focus" || (matches!(verb, "press" | "click" | "type") && rest.starts_with('#')) {
        return element(verb, right, rest);
    }
    let quoted = rest.strip_prefix(':').unwrap_or(rest); // `type: "text"` is accepted too
    let mut toks = tokens(rest);
    Ok(match verb {
        "move" => Line::Move {
            x: int(toks.next())?,
            y: int(toks.next())?,
        },
        "click" => {
            let (x, y) = (int(toks.next())?, int(toks.next())?);
            let mut button = if right { Button::Right } else { Button::Left };
            let mut count = 1;
            for t in toks {
                match t.to_ascii_lowercase().as_str() {
                    "left" => button = Button::Left,
                    "right" => button = Button::Right,
                    "middle" => button = Button::Middle,
                    "x1" => count = 1,
                    "x2" => count = 2,
                    "x3" => count = 3,
                    _ => return Err(format!("unknown click option {t}")),
                }
            }
            Line::Click { x, y, button, count }
        }
        "double" => Line::Double {
            x: int(toks.next())?,
            y: int(toks.next())?,
        },
        "drag" => Line::Drag {
            x1: int(toks.next())?,
            y1: int(toks.next())?,
            x2: int(toks.next())?,
            y2: int(toks.next())?,
        },
        "scroll" => Line::Scroll {
            x: int(toks.next())?,
            y: int(toks.next())?,
            dx: int(toks.next())?,
            dy: int(toks.next())?,
        },
        "type" => Line::Type {
            text: typed(unquote(quoted)?)?,
        },
        "press" => Line::Press { keys: combo(rest)? },
        "hold" | "release" => {
            let mut key = toks.next().ok_or("missing key")?.to_ascii_lowercase();
            if key == "mouse" {
                // hold mouse [left|right|middle] / release mouse [...]: a button, left by default.
                let button = toks
                    .next()
                    .map(str::to_ascii_lowercase)
                    .unwrap_or_else(|| "left".into());
                if !matches!(button.as_str(), "left" | "right" | "middle") {
                    return Err(format!("unknown mouse button {button:?}"));
                }
                key = format!("mouse_{button}");
            }
            if verb == "hold" {
                Line::Hold { key }
            } else {
                Line::Release { key }
            }
        }
        "wait" => match int(toks.next())? {
            ms if (0..=MAX_WAIT_MS as i64).contains(&ms) => Line::Wait { ms: ms as u64 },
            _ => return Err("wait out of range".into()),
        },
        "open" => {
            let target = unquote(quoted)?;
            if target.trim().is_empty()
                || target.chars().count() > MAX_OPEN_CHARS
                || target.chars().any(char::is_control)
            {
                return Err("open needs an app or folder name".into());
            }
            Line::Open { target }
        }
        "quit" => {
            let target = unquote(quoted)?;
            if target.trim().is_empty()
                || target.chars().count() > MAX_OPEN_CHARS
                || target.chars().any(char::is_control)
            {
                return Err("quit needs an app name".into());
            }
            Line::Quit { target }
        }
        "minimise" => {
            let target = unquote(quoted)?;
            if target.trim().is_empty()
                || target.chars().count() > MAX_OPEN_CHARS
                || target.chars().any(char::is_control)
            {
                return Err("minimise needs an app name".into());
            }
            Line::Minimise { target }
        }
        "volume" => Line::Volume { change: volume(rest)? },
        "bluetooth" => {
            let (sub, name) = rest.split_once(char::is_whitespace).unwrap_or((rest, ""));
            let connect = match sub.to_ascii_lowercase().as_str() {
                "connect" => true,
                "disconnect" => false,
                _ => return Err("bluetooth needs connect or disconnect and a quoted device name".into()),
            };
            let device = unquote(name)?;
            if device.trim().is_empty()
                || device.chars().count() > MAX_DEVICE_CHARS
                || device.chars().any(char::is_control)
            {
                return Err("bluetooth needs a device name".into());
            }
            Line::Bluetooth { connect, device }
        }
        "wifi" => Line::Wifi { op: wifi(rest)? },
        "media" => Line::Media { op: media(rest)? },
        "inspect" | "say" | "done" | "note" | "task" | "point" => Line::NoInput { verb: verb.into() },
        "" => return Err("empty line".into()),
        other => return Err(format!("unknown verb {other}")),
    })
}

/// `press #N`, `click #N`, `type #N "text"`, `focus #N`.
fn element(verb: &str, right: bool, rest: &str) -> Result<Line, String> {
    let (n, tail) = element_id(rest)?;
    if verb == "type" {
        if !is_quoted(tail) {
            return Err("type #N needs quoted text".into());
        }
        return Ok(Line::TypeElement {
            n,
            text: typed(unquote(tail)?)?,
        });
    }
    if right || !tail.is_empty() {
        return Err(format!("{verb} #N takes no options"));
    }
    Ok(if verb == "focus" {
        Line::FocusElement { n }
    } else {
        Line::PressElement { n }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_the_demo_script_and_elements() {
        assert_eq!(parse("move 640 360").unwrap(), Line::Move { x: 640, y: 360 });
        assert_eq!(
            parse("click 640 360 right x2").unwrap(),
            Line::Click {
                x: 640,
                y: 360,
                button: Button::Right,
                count: 2
            }
        );
        assert_eq!(
            parse(r#"type "hello \"you\"\n""#).unwrap(),
            Line::Type {
                text: "hello \"you\"\n".into()
            }
        );
        assert_eq!(
            parse("press cmd+Space").unwrap(),
            Line::Press {
                keys: vec!["cmd".into(), "space".into()]
            }
        );
        assert_eq!(parse("press #3").unwrap(), Line::PressElement { n: 3 });
        assert_eq!(parse("click #3").unwrap(), Line::PressElement { n: 3 });
        assert_eq!(
            parse(r#"type #2 "Jev""#).unwrap(),
            Line::TypeElement {
                n: 2,
                text: "Jev".into()
            }
        );
        assert_eq!(parse("focus #9").unwrap(), Line::FocusElement { n: 9 });
        assert_eq!(
            parse(r#"say "This is a dry run.""#).unwrap(),
            Line::NoInput { verb: "say".into() }
        );
        assert_eq!(parse("drag 1 2 3 4").unwrap().point(), Some((1, 2)));
        assert_eq!(parse("hold Control").unwrap(), Line::Hold { key: "control".into() });
        assert_eq!(
            parse("hold mouse").unwrap(),
            Line::Hold {
                key: "mouse_left".into()
            }
        );
        assert_eq!(
            parse("hold mouse right").unwrap(),
            Line::Hold {
                key: "mouse_right".into()
            }
        );
        assert_eq!(
            parse("release mouse").unwrap(),
            Line::Release {
                key: "mouse_left".into()
            }
        );
        assert_eq!(parse("release all").unwrap(), Line::Release { key: "all".into() });
        assert!(parse("hold mouse sideways").is_err());
    }

    /// Lines the Python parser accepts and sends on unchanged.
    #[test]
    fn reads_lines_as_models_write_them() {
        let click = |x, y, button| Line::Click { x, y, button, count: 1 };
        assert_eq!(parse("CLICK 10, 20").unwrap(), click(10, 20, Button::Left));
        assert_eq!(parse("click 10.6 20.5").unwrap(), click(11, 20, Button::Left)); // half to even
        assert_eq!(parse("right_click 3 4").unwrap(), click(3, 4, Button::Right));
        assert_eq!(parse("double_click 3 4").unwrap(), Line::Double { x: 3, y: 4 });
        assert_eq!(parse("hover 3 4").unwrap(), Line::Move { x: 3, y: 4 });
        assert_eq!(parse("sleep 250 ms").unwrap(), Line::Wait { ms: 250 });
        for (line, keys) in [
            ("hotkey ctrl + t", ["ctrl", "t"]),
            ("press cmd++", ["cmd", "+"]),
            ("press cmd+,", ["cmd", ","]),
        ] {
            assert_eq!(
                parse(line).unwrap(),
                Line::Press {
                    keys: keys.map(String::from).into()
                },
                "{line}"
            );
        }
        for (line, text) in [
            ("type hello", "hello"),
            ("write 'hi'", "hi"),
            (r#"type: "a""#, "a"),
            (r#"type "it\'s""#, "it's"),
            (r#"type "C:\dir""#, r"C:\dir"),
            (r#"type "a" b"#, r#""a" b"#),
        ] {
            assert_eq!(parse(line).unwrap(), Line::Type { text: text.into() }, "{line}");
        }
    }

    #[test]
    fn parses_quit() {
        let quit = parse(r#"quit "Brave""#).unwrap();
        assert_eq!(quit, Line::Quit { target: "Brave".into() });
        assert!(
            quit.posts_input() && quit.is_system(),
            "quit acts, so the mode gate applies"
        );
        assert!(parse(r#"quit """#).is_err());
    }

    #[test]
    fn parses_minimise() {
        let line = parse(r#"minimise "Spotify""#).unwrap();
        assert_eq!(
            line,
            Line::Minimise {
                target: "Spotify".into()
            }
        );
        assert!(
            line.posts_input() && line.is_system(),
            "minimise acts, so the mode gate applies"
        );
        assert!(parse(r#"minimise """#).is_err());
    }

    #[test]
    fn parses_open() {
        let open = parse(r#"open "Notepad""#).unwrap();
        assert_eq!(
            open,
            Line::Open {
                target: "Notepad".into()
            }
        );
        assert!(open.posts_input(), "open acts, so the mode gate applies");
    }

    #[test]
    fn parses_media() {
        let id = "37i9dQZF1DXcBWIGoYBM5M";
        for (line, op) in [
            ("media play", Media::Play),
            ("media PAUSE", Media::Pause),
            ("media toggle", Media::Toggle),
            ("media next", Media::Next),
            ("media previous", Media::Previous),
            ("media now", Media::Now),
            (
                &format!("media open \"spotify:playlist:{id}\"") as &str,
                Media::Open(format!("spotify:playlist:{id}")),
            ),
        ] {
            let parsed = parse(line).unwrap();
            assert_eq!(parsed, Line::Media { op: op.clone() }, "{line}");
            assert!(parsed.posts_input() && parsed.is_system(), "media acts on the computer");
        }
        for bad in [
            "media",
            "media stop",
            "media play now",
            "media open \"https://open.spotify.com/x\"",
            "media open \"spotify:playlist:short\"",
            "media open \"spotify:user:37i9dQZF1DXcBWIGoYBM5M\"",
            "media open \"spotify:track:37i9dQZF1DXcBWIGoYBM5M:extra\"",
        ] {
            assert!(parse(bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn parses_wifi() {
        for (line, op) in [
            ("wifi on", Wifi::Radio(true)),
            ("wifi OFF", Wifi::Radio(false)),
            ("wifi disconnect", Wifi::Disconnect),
            ("wifi connect \"Home 5G\"", Wifi::Connect("Home 5G".into())),
            ("wifi connect Office", Wifi::Connect("Office".into())),
        ] {
            let parsed = parse(line).unwrap();
            assert_eq!(parsed, Line::Wifi { op: op.clone() }, "{line}");
            assert!(parsed.posts_input(), "wifi acts, so the mode gate applies");
        }
        assert_eq!(Wifi::Connect("Home".into()).to_string(), "wifi connect");
        for line in [
            "wifi",
            "wifi toggle",
            "wifi on now",
            "wifi connect",
            "wifi connect \"\"",
            "wifi connect \"Ho",
        ] {
            assert!(parse(line).is_err(), "{line}");
        }
    }

    #[test]
    fn parses_volume() {
        for (line, change) in [
            ("volume 30", Volume::Set(30)),
            ("volume 0", Volume::Set(0)),
            ("volume 30%", Volume::Set(30)),
            ("volume +5", Volume::Step(5)),
            ("volume -100", Volume::Step(-100)),
            ("volume mute", Volume::Mute(true)),
            ("volume UNMUTE", Volume::Mute(false)),
            ("volume output \"WH-1000XM4\"", Volume::Output("WH-1000XM4".into())),
            (
                "volume OUTPUT 'Laptop speakers'",
                Volume::Output("Laptop speakers".into()),
            ),
            ("volume output headphones", Volume::Output("headphones".into())),
        ] {
            let parsed = parse(line).unwrap();
            assert_eq!(parsed, Line::Volume { change }, "{line}");
            assert!(parsed.posts_input(), "volume acts, so the mode gate applies");
        }
        assert_eq!(Volume::Step(-10).to_string(), "volume -10");
        assert_eq!(Volume::Step(10).to_string(), "volume +10");
        assert_eq!(Volume::Output("TV".into()).to_string(), "volume output \"TV\"");
        for line in [
            "volume",
            "volume 101",
            "volume +0",
            "volume +101",
            "volume loud",
            "volume 1.5",
            "volume 0030",
            "volume --5",
            "volume output",
            "volume output \"\"",
            "volume output \"Head",
        ] {
            assert!(parse(line).is_err(), "{line}");
        }
    }

    #[test]
    fn parses_bluetooth() {
        assert_eq!(
            parse(r#"bluetooth connect "Sony WH-1000XM5""#).unwrap(),
            Line::Bluetooth {
                connect: true,
                device: "Sony WH-1000XM5".into()
            }
        );
        let off = parse("bluetooth DISCONNECT 'headphones'").unwrap();
        assert_eq!(
            off,
            Line::Bluetooth {
                connect: false,
                device: "headphones".into()
            }
        );
        assert!(off.posts_input(), "bluetooth acts, so the mode gate applies");
        for line in [
            "bluetooth",
            "bluetooth connect",
            r#"bluetooth pair "x""#,
            r#"bluetooth connect """#,
        ] {
            assert!(parse(line).is_err(), "{line}");
        }
    }

    #[test]
    fn rejects_malformed_lines() {
        for bad in [
            "",
            "click",
            "click 1",
            "click 1 2 sideways",
            "click 1 2 x9",
            "click 1e3 2",
            "click1 2",
            r#"type "cut off"#,
            r#"type """#,
            "press",
            "press a++b",
            "press +",
            "focus 3",
            "press #0",
            "press #3 x2",
            "right_click #3",
            "type #2 hello",
            "hold mouse sideways",
            "wait 99999",
            "scroll 0 0 0 2147483648",
            r#"open """#,
            "open \"a\nb\"",
            "rm -rf /",
        ] {
            assert!(parse(bad).is_err(), "{bad}");
        }
        let long = format!("type \"{}\"", "a".repeat(MAX_TYPE_CHARS + 1));
        assert!(parse(&long).is_err());
    }
}
