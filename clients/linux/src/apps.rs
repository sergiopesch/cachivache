//! `open "Files"`: find the app or folder the model named, and open it.
//!
//! Apps come from desktop entries (freedesktop Desktop Entry spec) in
//! `$XDG_DATA_HOME/applications` and every `$XDG_DATA_DIRS/*/applications`,
//! the same list the desktop's app grid shows. A name matches an entry's
//! desktop id (`org.gnome.Nautilus`), its `Name`, a localized `Name[xx]`, its
//! `GenericName` or the program in `Exec`, case-insensitively. Folders are
//! the home folder and the XDG user directories (`Downloads`, `Documents`...).
//!
//! Matching is pure and tested on any OS; launching (`gio`) is Linux only.
//! Nothing here runs a command line from a desktop entry itself: `gio launch`
//! and `gio open` do that, as the desktop would.

use std::collections::{BTreeMap, HashSet};
use std::path::{Path, PathBuf};

use freefall_client_core::backend::OpenScope;

/// One application desktop entry.
#[derive(Debug, Clone, PartialEq)]
pub struct App {
    /// Desktop id: the file name without `.desktop` (`org.gnome.Nautilus`).
    pub id: String,
    pub path: PathBuf,
    /// Every name the entry answers to, lowercased: Name, Name[xx], GenericName,
    /// the Exec program.
    pub names: Vec<String>,
    /// The display `Name`, for messages.
    pub name: String,
}

/// What `open` resolved to.
#[derive(Debug, Clone, PartialEq)]
pub enum Target {
    App(App),
    Folder(PathBuf),
}

fn norm(s: &str) -> String {
    let s = s.trim().trim_matches('"').trim();
    let s = s.strip_suffix(".desktop").unwrap_or(s);
    s.to_lowercase()
}

/// Parse a desktop entry. None for anything the app grid would not show:
/// not an Application, Hidden, NoDisplay, or without a Name.
pub fn parse_entry(id: &str, path: &Path, text: &str) -> Option<App> {
    let mut in_main = false;
    let mut kv: BTreeMap<String, String> = BTreeMap::new();
    let mut localized: Vec<String> = Vec::new();
    for raw in text.lines() {
        let line = raw.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if line.starts_with('[') {
            in_main = line == "[Desktop Entry]";
            continue;
        }
        if !in_main {
            continue;
        }
        let Some((k, v)) = line.split_once('=') else { continue };
        let (k, v) = (k.trim(), v.trim());
        if k.starts_with("Name[") && k.ends_with(']') {
            localized.push(v.to_string());
        } else {
            kv.entry(k.to_string()).or_insert_with(|| v.to_string());
        }
    }
    let truthy = |k: &str| kv.get(k).is_some_and(|v| v.eq_ignore_ascii_case("true"));
    if kv.get("Type").map(String::as_str) != Some("Application") || truthy("Hidden") || truthy("NoDisplay") {
        return None;
    }
    let name = kv.get("Name")?.clone();
    let mut names = vec![norm(id), norm(&name)];
    // The last part of a reverse-DNS id: org.gnome.Nautilus -> nautilus.
    if let Some(last) = id.rsplit('.').next().filter(|l| *l != id) {
        names.push(norm(last));
    }
    names.extend(localized.iter().map(|n| norm(n)));
    if let Some(g) = kv.get("GenericName") {
        names.push(norm(g));
    }
    if let Some(prog) = kv.get("Exec").and_then(|e| e.split_whitespace().next()) {
        let prog = prog.trim_matches('"');
        names.push(norm(prog.rsplit('/').next().unwrap_or(prog)));
    }
    names.retain(|n| !n.is_empty());
    names.dedup();
    Some(App {
        id: id.to_string(),
        path: path.to_path_buf(),
        names,
        name,
    })
}

/// `$XDG_CONFIG_HOME/user-dirs.dirs` lines like
/// `XDG_DOWNLOAD_DIR="$HOME/Downloads"` -> ("download", /home/u/Downloads).
pub fn parse_user_dirs(text: &str, home: &Path) -> Vec<(String, PathBuf)> {
    let mut out = Vec::new();
    for line in text.lines() {
        let line = line.trim();
        let Some(rest) = line.strip_prefix("XDG_") else {
            continue;
        };
        let Some((key, val)) = rest.split_once("_DIR=") else {
            continue;
        };
        let val = val.trim().trim_matches('"');
        let path = match val.strip_prefix("$HOME") {
            Some(tail) => home.join(tail.trim_start_matches('/')),
            None if val.starts_with('/') => PathBuf::from(val),
            None => continue,
        };
        // XDG sets a directory to $HOME to disable it.
        if path == home {
            continue;
        }
        out.push((key.to_lowercase(), path));
    }
    out
}

/// Folder names the model may use: "home", each XDG key ("download",
/// "documents"...) with and without a trailing s, and each folder's own name.
pub fn folders(home: &Path, user_dirs: &[(String, PathBuf)]) -> Vec<(String, PathBuf)> {
    let mut out = vec![
        ("home".to_string(), home.to_path_buf()),
        ("~".to_string(), home.to_path_buf()),
    ];
    for (key, path) in user_dirs {
        out.push((key.clone(), path.clone()));
        out.push((format!("{key}s"), path.clone()));
        if let Some(n) = path.file_name().and_then(|n| n.to_str()) {
            out.push((norm(n), path.clone()));
        }
    }
    out
}

/// Resolve `query` to one app or folder. Exact names win; an app and a folder
/// with the same name go to the folder only when the query names the folder
/// itself ("Downloads"), never by accident. Two different apps answering to the
/// same name are refused rather than guessed.
pub fn resolve(query: &str, apps: &[App], folders: &[(String, PathBuf)]) -> Result<Target, String> {
    resolve_scoped(query, apps, folders, OpenScope::Normal)
}

/// [`resolve`] for a session's scope: with AppOnly or Private, folders
/// are not candidates, so an app and a folder sharing a name ("Music") open
/// the app, never a file manager.
pub fn resolve_scoped(
    query: &str,
    apps: &[App],
    folders: &[(String, PathBuf)],
    scope: OpenScope,
) -> Result<Target, String> {
    // "Firefox (firefox.desktop)" narrows an app-only lookup. Resolve the
    // name first so a stale or unrelated ID never launches a different app.
    let choice = if scope == OpenScope::AppOnly {
        query.strip_suffix(".desktop)").and_then(|s| s.rsplit_once(" ("))
    } else {
        None
    };
    let q = norm(choice.map_or(query, |(name, _)| name));
    if q.is_empty() {
        return Err("bad_command: open needs a name".into());
    }
    if scope == OpenScope::Normal
        && let Some((_, p)) = folders.iter().find(|(n, _)| *n == q)
    {
        return Ok(Target::Folder(p.clone()));
    }
    // Snap desktop entries may have a longer display name and Exec=env.
    // Match only the main entry, never a helper or a package prefix.
    // In a normal (full screen) session any snap's main entry counts: the
    // user asks for "Brave" and brave_brave.desktop may say "Brave Web
    // Browser" and run it through env (16 Dec ThinkPad test).
    let snap_id = match (scope, q.as_str()) {
        (OpenScope::AppOnly, "brave" | "chromium" | "firefox" | "thunderbird" | "spotify" | "vlc") => {
            Some(format!("{q}_{q}"))
        }
        (OpenScope::Normal, q) if !q.contains(' ') => Some(format!("{q}_{q}")),
        _ => None,
    };
    let mut hits: Vec<&App> = apps
        .iter()
        .filter(|a| a.names.contains(&q) || snap_id.as_ref() == Some(&a.id))
        .collect();
    // Debian's Firefox ESR has its own name, executable and desktop ID.
    // Prefer a normal Firefox match when both editions are installed.
    if hits.is_empty() && scope == OpenScope::AppOnly && q == "firefox" {
        hits.extend(apps.iter().find(|a| a.id == "firefox-esr"));
    }
    if let Some((_, id)) = choice {
        hits.retain(|a| a.id == id);
    }
    // Same id from two data dirs: the first one (higher priority) wins.
    let mut seen = std::collections::HashSet::new();
    hits.retain(|a| seen.insert(a.id.clone()));
    match hits.as_slice() {
        [one] => Ok(Target::App((*one).clone())),
        [] => Err(format!("unknown_app: no app or folder called \"{}\"", query.trim())),
        many => {
            let ids: Vec<&str> = many.iter().map(|a| a.id.as_str()).collect();
            if scope == OpenScope::AppOnly {
                return Err(format!("ambiguous_app: {}", serde_json::json!(ids)));
            }
            Err(format!(
                "ambiguous_app: \"{}\" matches {}",
                query.trim(),
                ids.join(", ")
            ))
        }
    }
}

/// Application directories in priority order (user first), from the XDG
/// variables as given.
pub fn app_dirs(home: &Path, data_home: Option<&str>, data_dirs: Option<&str>) -> Vec<PathBuf> {
    let mut dirs = vec![match data_home.filter(|d| !d.is_empty()) {
        Some(d) => PathBuf::from(d).join("applications"),
        None => home.join(".local/share/applications"),
    }];
    let system = data_dirs
        .filter(|d| !d.is_empty())
        .unwrap_or("/usr/local/share:/usr/share");
    dirs.extend(
        system
            .split(':')
            .filter(|d| !d.is_empty())
            .map(|d| PathBuf::from(d).join("applications")),
    );
    dirs
}

/// Read every desktop entry under `dirs` (one level, plus subfolders, whose
/// ids use `-` for `/` as the spec says). `dirs` go from most to least
/// important: the first file for an id wins, even a Hidden or NoDisplay one,
/// so a user override hides or renames the system entry.
pub fn load_apps(dirs: &[PathBuf]) -> Vec<App> {
    load_apps_stamped(dirs).0
}

/// Every directory and desktop file read, with its modification time and
/// size (None if missing).
type Stamp = Vec<(PathBuf, Option<(std::time::SystemTime, u64)>)>;

fn stamp_of(p: &Path) -> Option<(std::time::SystemTime, u64)> {
    let m = std::fs::metadata(p).ok()?;
    Some((m.modified().ok()?, m.len()))
}

/// [`load_apps`], plus a stamp of every directory it read, so a cache can
/// tell when an entry was added, removed or renamed.
fn load_apps_stamped(dirs: &[PathBuf]) -> (Vec<App>, Stamp) {
    fn walk(base: &Path, dir: &Path, seen: &mut HashSet<String>, out: &mut Vec<App>, stamp: &mut Stamp, depth: u8) {
        stamp.push((dir.to_path_buf(), stamp_of(dir)));
        let Ok(rd) = std::fs::read_dir(dir) else { return };
        let mut entries: Vec<_> = rd.flatten().map(|e| e.path()).collect();
        entries.sort();
        for p in entries {
            if p.is_dir() && depth < 3 {
                walk(base, &p, seen, out, stamp, depth + 1);
            } else if p.extension().is_some_and(|e| e == "desktop") {
                let rel = p.strip_prefix(base).unwrap_or(&p).with_extension("");
                let id = rel.to_string_lossy().replace('/', "-");
                if seen.contains(&id) {
                    continue;
                }
                stamp.push((p.clone(), stamp_of(&p)));
                let Ok(text) = std::fs::read_to_string(&p) else {
                    continue;
                };
                seen.insert(id.clone());
                if let Some(app) = parse_entry(&id, &p, &text) {
                    out.push(app);
                }
            }
        }
    }
    let (mut seen, mut out, mut stamp) = (HashSet::new(), Vec::new(), Vec::new());
    for d in dirs {
        walk(d, d, &mut seen, &mut out, &mut stamp, 0);
    }
    (out, stamp)
}

/// The desktop entries, read once and kept until a directory or an entry
/// changes. Checking costs one `stat` per directory and entry instead of
/// reading and parsing every file. A change inside one clock tick can slip
/// past the stamps, so [`AppIndex::resolve`] also re-reads the entry it is
/// about to launch.
#[derive(Default)]
pub struct AppIndex {
    dirs: Vec<PathBuf>,
    stamp: Stamp,
    apps: Vec<App>,
    loaded: bool,
}

impl AppIndex {
    /// The apps under `dirs`, reloaded only when something changed.
    pub fn apps(&mut self, dirs: &[PathBuf]) -> &[App] {
        let fresh = self.loaded && self.dirs == dirs && self.stamp.iter().all(|(p, s)| stamp_of(p) == *s);
        if !fresh {
            let (apps, stamp) = load_apps_stamped(dirs);
            *self = AppIndex {
                dirs: dirs.to_vec(),
                stamp,
                apps,
                loaded: true,
            };
        }
        &self.apps
    }

    /// [`resolve_scoped`] over the index, with the chosen entry re-read from
    /// disk: if it no longer parses to the same entry (edited in place, now
    /// hidden or renamed), the index is rebuilt and the name resolved again,
    /// so a stale cache never launches a different app.
    pub fn resolve(
        &mut self,
        dirs: &[PathBuf],
        query: &str,
        folders: &[(String, PathBuf)],
        scope: OpenScope,
    ) -> Result<Target, String> {
        let target = resolve_scoped(query, self.apps(dirs), folders, scope)?;
        if let Target::App(app) = &target {
            let now = std::fs::read_to_string(&app.path)
                .ok()
                .and_then(|text| parse_entry(&app.id, &app.path, &text));
            if now.as_ref() != Some(app) {
                self.loaded = false;
                return resolve_scoped(query, self.apps(dirs), folders, scope);
            }
        }
        Ok(target)
    }
}

/// The one installed web browser whose display name holds `query` as whole
/// words ("chrome" -> "Google Chrome"), or None: no such browser, or more
/// than one. Only for an open that carries a web address, after the exact
/// name found nothing; `read` gives an entry's text as it is now.
pub fn browser_by_word(query: &str, apps: &[App], read: impl Fn(&App) -> String) -> Option<App> {
    let words = |s: &str| -> Vec<String> {
        s.to_lowercase()
            .split(|c: char| !c.is_alphanumeric())
            .filter(|w| !w.is_empty())
            .map(str::to_owned)
            .collect()
    };
    let q = words(&norm(query));
    if q.is_empty() {
        return None;
    }
    // The index may be stale (an entry renamed or hidden in place, Codex on
    // #803): every candidate is parsed again from its file as it is now,
    // and only what it says now counts.
    let mut seen = std::collections::HashSet::new();
    let mut hits = apps.iter().filter_map(|a| {
        if !seen.insert(a.id.clone()) {
            return None;
        }
        let text = read(a);
        let now = parse_entry(&a.id, &a.path, &text)?;
        let name = words(&now.name);
        (name.windows(q.len()).any(|w| w == q.as_slice()) && takes_web_address(&text)).then_some(now)
    });
    match (hits.next(), hits.next()) {
        (Some(one), None) => Some(one),
        _ => None,
    }
}

/// True when the first line of `gio mime x-scheme-handler/https` names a
/// Brave desktop entry as the default ("…: brave_brave.desktop").
pub fn default_is_brave(gio_mime: &str) -> bool {
    gio_mime
        .lines()
        .next()
        .and_then(|line| line.rsplit(": ").next())
        .map(|id| id.trim().to_lowercase())
        .is_some_and(|id| {
            id.ends_with(".desktop") && (id.starts_with("brave_brave") || id.starts_with("brave-browser"))
        })
}

/// A plain https address that is safe to hand to `gio open`: a host with a
/// dot, then only path and query characters. No user info, port, spaces or
/// control characters, so it cannot read as an option or another scheme.
pub fn web_url(s: &str) -> bool {
    let Some(rest) = s.strip_prefix("https://") else {
        return false;
    };
    if s.len() > 200 {
        return false;
    }
    let (host, tail) = rest.split_at(rest.find(['/', '?', '#']).unwrap_or(rest.len()));
    let host_ok = host.contains('.')
        && host.split('.').all(|part| {
            !part.is_empty()
                && !part.starts_with('-')
                && !part.ends_with('-')
                && part.chars().all(|c| c.is_ascii_alphanumeric() || c == '-')
        });
    host_ok
        && tail
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || "-._~/?=&%+#".contains(c))
}

/// How long a handshake waits for `gio mime` (usually about 10 ms).
const MIME_WAIT: std::time::Duration = std::time::Duration::from_millis(300);

/// What a quick helper printed, or None when it failed, printed too much or
/// was still running after `wait` (it is then killed and reaped here).
pub fn helper_output(program: &str, args: &[&str], wait: std::time::Duration) -> Option<String> {
    use std::io::Read;
    use std::process::{Command, Stdio};
    let mut child = Command::new(program)
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .ok()?;
    let mut pipe = child.stdout.take()?;
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let mut out = Vec::new();
        // The cap keeps a helper that never stops printing from growing this.
        let _ = pipe.by_ref().take(64 * 1024).read_to_end(&mut out);
        let _ = tx.send(out);
    });
    let start = std::time::Instant::now();
    let out = rx.recv_timeout(wait).ok();
    // The pipe can close a moment before the helper exits: give the exit
    // the rest of the same deadline before giving up on it.
    let mut status = None;
    while out.is_some() {
        match child.try_wait() {
            Ok(Some(st)) => {
                status = Some(st);
                break;
            }
            Ok(None) if start.elapsed() < wait => std::thread::sleep(std::time::Duration::from_millis(2)),
            _ => break,
        }
    }
    if status.is_none() {
        let _ = child.kill();
        let _ = child.wait();
    }
    let out = out?;
    (status?.success() && out.len() < 64 * 1024).then(|| String::from_utf8_lossy(&out).into_owned())
}

/// How long the session waits for `gio` to hand an app over. Kept short:
/// the session thread also polls the stop shortcut between commands.
const GIO_WAIT: std::time::Duration = std::time::Duration::from_secs(2);

/// Run a launcher helper (`gio`) and wait up to `wait` for it to exit, not
/// for the app it starts. A zero exit is a confirmed launch; a non-zero exit
/// is an error; a helper still running at the deadline is reported as
/// unconfirmed (it may still fail) and reaped in the background. Output goes
/// nowhere: the app inherits it and would keep a pipe open for its life.
pub fn run_helper(program: &str, args: &[std::ffi::OsString], wait: std::time::Duration) -> Result<(), String> {
    use std::process::{Command, Stdio};
    let what = args
        .first()
        .map(|a| a.to_string_lossy().into_owned())
        .unwrap_or_default();
    let mut child = Command::new(program)
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|e| format!("could not run {program}: {e}"))?;
    let start = std::time::Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(st)) if st.success() => return Ok(()),
            Ok(Some(st)) => return Err(format!("launch_failed: {program} {what} exited with {st}")),
            Err(e) => return Err(format!("launch_failed: {program} {what}: {e}")),
            Ok(None) if start.elapsed() >= wait => {
                std::thread::spawn(move || child.wait());
                return Err(format!(
                    "launch_unconfirmed: {program} {what} still running after {} ms; check the screen",
                    wait.as_millis()
                ));
            }
            Ok(None) => std::thread::sleep(std::time::Duration::from_millis(20)),
        }
    }
}

/// Plain std, so it also builds in the Windows cross-check (where `run_real`
/// fails earlier, before any launch).
/// Opens apps with `gio launch <desktop file>` and folders with `gio open`,
/// sets the volume with `wpctl` (`audio`), and Wi-Fi with `nmcli` (`wifi`).
#[derive(Default)]
pub struct GioLauncher {
    index: std::cell::RefCell<AppIndex>,
    audio: crate::audio::Wpctl,
    wifi: crate::wifi::Nmcli,
}

// Probe just the exact Snap ID at session start. A hidden user override
// wins over the system launcher, just as it does in the full index.
fn has_brave_snap(dirs: &[PathBuf]) -> bool {
    for dir in dirs {
        let path = dir.join("brave_brave.desktop");
        if !path.is_file() {
            continue;
        }
        let Ok(entry) = std::fs::read_to_string(&path) else {
            return false;
        };
        return parse_entry("brave_brave", &path, &entry).is_some();
    }
    false
}

impl freefall_client_core::backend::Launcher for GioLauncher {
    fn supports_brave_snap(&self) -> bool {
        let Some(home) = std::env::var_os("HOME") else {
            return false;
        };
        let data_home = std::env::var("XDG_DATA_HOME").ok();
        let data_dirs = std::env::var("XDG_DATA_DIRS").ok();
        has_brave_snap(&app_dirs(Path::new(&home), data_home.as_deref(), data_dirs.as_deref()))
    }

    fn supports_url(&self) -> bool {
        true
    }

    fn supports_url_brave(&self) -> bool {
        // `gio mime` names the handler `gio open` will use for an address.
        // Asked on every full-screen handshake, so it gets a short deadline:
        // a slow or hung helper only means the capability is left out.
        helper_output("gio", &["mime", "x-scheme-handler/https"], MIME_WAIT).is_some_and(|out| default_is_brave(&out))
    }

    fn supports_quit(&self) -> bool {
        true
    }

    fn supports_minimise(&self) -> bool {
        true
    }

    fn supports_url_in_app(&self) -> bool {
        true
    }

    fn open_address_in(&self, name: &str, address: &str) -> Result<&'static str, String> {
        if !web_url(address) {
            return Err("bad_command: open takes a browser name and a plain https address".into());
        }
        let home = std::env::var_os("HOME").map(PathBuf::from).ok_or("no HOME")?;
        let data_home = std::env::var("XDG_DATA_HOME").ok();
        let data_dirs = std::env::var("XDG_DATA_DIRS").ok();
        let dirs = app_dirs(&home, data_home.as_deref(), data_dirs.as_deref());
        // An installed app by name only: never a folder, never a guess.
        let found = self.index.borrow_mut().resolve(&dirs, name, &[], OpenScope::AppOnly);
        let app = match found {
            Ok(Target::App(app)) => app,
            Ok(Target::Folder(_)) => return Err(format!("unknown_app: \"{name}\" is not an app")),
            // Round 59: he says "Chrome", the entry is called "Google
            // Chrome". The one web browser whose name holds his word.
            Err(e) if e.starts_with("unknown_app") => {
                let mut index = self.index.borrow_mut();
                let read = |a: &App| std::fs::read_to_string(&a.path).unwrap_or_default();
                browser_by_word(name, index.apps(&dirs), read).ok_or(e)?
            }
            Err(e) => return Err(e),
        };
        let entry = std::fs::read_to_string(&app.path).unwrap_or_default();
        if !takes_web_address(&entry) {
            return Err(format!("bad_command: \"{}\" is not a web browser", app.name));
        }
        // `gio launch FILE ARG` hands the address to the entry's `%u`.
        let args: Vec<std::ffi::OsString> = vec!["launch".into(), app.path.into_os_string(), address.into()];
        run_helper("gio", &args, GIO_WAIT).map_err(|e| format!("{e} (opening a web address in \"{name}\")"))?;
        Ok("gio-launch-url")
    }

    fn quit(&self, name: &str) -> Result<&'static str, String> {
        let home = std::env::var_os("HOME").map(PathBuf::from).ok_or("no HOME")?;
        let data_home = std::env::var("XDG_DATA_HOME").ok();
        let data_dirs = std::env::var("XDG_DATA_DIRS").ok();
        let dirs = app_dirs(&home, data_home.as_deref(), data_dirs.as_deref());
        // An installed app by name only: never a folder, never a guess.
        let app = match self.index.borrow_mut().resolve(&dirs, name, &[], OpenScope::AppOnly)? {
            Target::App(app) => app,
            Target::Folder(_) => return Err(format!("unknown_app: \"{name}\" is not an app")),
        };
        let entry = std::fs::read_to_string(&app.path).unwrap_or_default();
        let key = quit_key(&app.id, &entry);
        quit_running(&key, &app.name)
    }

    fn minimise(&self, name: &str) -> Result<&'static str, String> {
        let home = std::env::var_os("HOME").map(PathBuf::from).ok_or("no HOME")?;
        let data_home = std::env::var("XDG_DATA_HOME").ok();
        let data_dirs = std::env::var("XDG_DATA_DIRS").ok();
        let dirs = app_dirs(&home, data_home.as_deref(), data_dirs.as_deref());
        // An installed app by name only, as for quit: never a folder.
        let app = match self.index.borrow_mut().resolve(&dirs, name, &[], OpenScope::AppOnly)? {
            Target::App(app) => app,
            Target::Folder(_) => return Err(format!("unknown_app: \"{name}\" is not an app")),
        };
        let entry = std::fs::read_to_string(&app.path).unwrap_or_default();
        minimise_running(&quit_key(&app.id, &entry), &window_class(&app.id, &entry), &app.name)
    }

    fn supports_desktop_id(&self) -> bool {
        true
    }

    fn supports_app_only(&self) -> bool {
        true
    }

    fn volume(&self, change: &freefall_client_core::lines::Volume) -> Result<&'static str, String> {
        self.audio.apply(change)
    }

    fn volume_level(&self) -> Option<freefall_client_core::backend::VolumeLevel> {
        self.audio.level()
    }

    fn bluetooth(
        &self,
        connect: bool,
        device: &str,
    ) -> Result<Box<dyn freefall_client_core::backend::Pending>, String> {
        #[cfg(target_os = "linux")]
        {
            use crate::bluetooth_dbus::{Bluez, Running};
            Ok(Box::new(Running::start(Bluez::system()?, connect, device)?))
        }
        #[cfg(not(target_os = "linux"))]
        {
            let _ = (connect, device);
            Err("bad_command: Bluetooth needs Linux".into())
        }
    }

    fn supports_exact_devices(&self) -> bool {
        true
    }

    fn bluetooth_exact(
        &self,
        connect: bool,
        alias: &str,
    ) -> Result<Box<dyn freefall_client_core::backend::Pending>, String> {
        #[cfg(target_os = "linux")]
        {
            use crate::bluetooth_dbus::{Bluez, Running};
            Ok(Box::new(Running::start_matching(
                Bluez::system()?,
                connect,
                alias,
                true,
            )?))
        }
        #[cfg(not(target_os = "linux"))]
        {
            let _ = (connect, alias);
            Err("bad_command: Bluetooth needs Linux".into())
        }
    }

    fn audio_output_exact(&self, name: &str) -> Result<Box<dyn freefall_client_core::backend::Pending>, String> {
        Ok(Box::new(crate::audio::OutputSwitch::start_matching(
            self.audio.clone(),
            name,
            true,
        )))
    }

    fn wifi(
        &self,
        op: &freefall_client_core::lines::Wifi,
    ) -> Result<Box<dyn freefall_client_core::backend::Pending>, String> {
        Ok(Box::new(crate::wifi::WifiSwitch::start(self.wifi.clone(), op.clone())))
    }

    fn supports_media(&self) -> bool {
        cfg!(target_os = "linux")
    }

    fn media(
        &self,
        op: &freefall_client_core::lines::Media,
    ) -> Result<Box<dyn freefall_client_core::backend::Pending>, String> {
        #[cfg(target_os = "linux")]
        {
            use crate::media::{MediaRun, Mpris, Player, START_WAIT, starts_app};
            let player = std::sync::Arc::new(Mpris::session()?);
            // Start Spotify only for a play, and only when it is not running.
            let launched = starts_app(op) && !player.running()?;
            // Music plays in the background: the window we start is
            // minimised as soon as it maps (Sergio, 16 Dec). Windows already
            // open are left alone, and the watch ends with the request.
            let watch = launched.then(|| crate::hide::spawn("spotify"));
            if launched && let Err(e) = self.open("Spotify", OpenScope::AppOnly) {
                if let Some(w) = &watch {
                    w.stop();
                }
                return Err(format!("media_failed: could not start Spotify: {e}"));
            }
            Ok(Box::new(
                MediaRun::start(player, op.clone(), launched, START_WAIT).with_watch(watch),
            ))
        }
        #[cfg(not(target_os = "linux"))]
        {
            let _ = op;
            Err("bad_command: music control needs Linux".into())
        }
    }

    fn audio_output(&self, device: &str) -> Result<Box<dyn freefall_client_core::backend::Pending>, String> {
        Ok(Box::new(crate::audio::OutputSwitch::start(self.audio.clone(), device)))
    }

    fn open(&self, name: &str, scope: OpenScope) -> Result<&'static str, String> {
        // A web address: the default browser takes it (a new tab in the
        // window that is already open). Never for a session bound to one app.
        if name.starts_with("https://") {
            if scope == OpenScope::Private || !web_url(name) {
                return Err("bad_command: open takes an app, a folder or a plain https address".into());
            }
            run_helper("gio", &["open".into(), name.into()], GIO_WAIT)
                .map_err(|e| format!("{e} (opening a web address)"))?;
            return Ok("gio-url");
        }
        let home = std::env::var_os("HOME").map(PathBuf::from).ok_or("no HOME")?;
        let data_home = std::env::var("XDG_DATA_HOME").ok();
        let data_dirs = std::env::var("XDG_DATA_DIRS").ok();
        let dirs = app_dirs(&home, data_home.as_deref(), data_dirs.as_deref());
        let config = std::env::var_os("XDG_CONFIG_HOME")
            .map(PathBuf::from)
            .unwrap_or_else(|| home.join(".config"));
        let user_dirs = std::fs::read_to_string(config.join("user-dirs.dirs"))
            .map(|t| parse_user_dirs(&t, &home))
            .unwrap_or_default();
        let (args, via): (Vec<std::ffi::OsString>, &'static str) =
            match self
                .index
                .borrow_mut()
                .resolve(&dirs, name, &folders(&home, &user_dirs), scope)?
            {
                Target::App(app) => (vec!["launch".into(), app.path.into_os_string()], "gio-launch"),
                Target::Folder(p) => {
                    if !p.is_dir() {
                        return Err(format!("unknown_app: folder {} does not exist", p.display()));
                    }
                    (vec!["open".into(), p.into_os_string()], "gio-open")
                }
            };
        run_helper("gio", &args, GIO_WAIT).map_err(|e| format!("{e} (opening \"{name}\")"))?;
        Ok(via)
    }
}

/// The desktop entry `text` is a web browser that takes an address: it says
/// it handles https, it is in the WebBrowser category, and its main `Exec`
/// has a place for one (`%u` or `%U`). An app that only registers for https
/// links (a chat app, a helper whose Exec is `false`) is not one.
pub fn takes_web_address(text: &str) -> bool {
    let mut in_main = false;
    let (mut https, mut browser, mut place) = (false, false, false);
    for raw in text.lines() {
        let line = raw.trim();
        if line.starts_with('[') {
            in_main = line == "[Desktop Entry]";
            continue;
        }
        if !in_main {
            continue;
        }
        let Some((k, v)) = line.split_once('=') else { continue };
        match k.trim() {
            "MimeType" => https = v.split(';').any(|m| m.trim() == "x-scheme-handler/https"),
            "Categories" => browser = v.split(';').any(|c| c.trim() == "WebBrowser"),
            "Exec" => place = v.split_whitespace().any(|a| a == "%u" || a == "%U"),
            _ => {}
        }
    }
    https && browser && place
}

/// How a running app's processes are told apart: by the systemd scope or
/// service the desktop started them in.
#[derive(Debug, Clone, PartialEq)]
pub enum QuitKey {
    /// A snap command (`Exec` runs `/snap/bin/<snap>[.<app>]`): its scope is
    /// `snap.<snap>.<app>-<uuid>.scope`.
    Snap { snap: String, app: String },
    /// Anything else: `app-[gnome-]<desktop id>-<n>.scope` or `app-<id>.service`.
    DesktopId(String),
}

/// The window class an app's X11 windows carry, for a window that gives no
/// pid: the entry's `StartupWMClass`, else its whole desktop id (never a
/// part of it: Codex on #843).
pub fn window_class(id: &str, entry: &str) -> String {
    entry
        .lines()
        .filter_map(|l| l.strip_prefix("StartupWMClass="))
        .map(str::trim)
        .find(|c| !c.is_empty())
        .unwrap_or(id)
        .to_string()
}

/// Minimise the shown windows of the app behind `key`: its processes, or
/// its window class. Nothing is closed.
#[cfg(target_os = "linux")]
fn minimise_running(key: &QuitKey, class: &str, name: &str) -> Result<&'static str, String> {
    let pids: std::collections::HashSet<u32> = running()
        .iter()
        .filter(|p| p.pid > 1 && in_quit_group(&p.unit, key))
        .map(|p| p.pid)
        .collect();
    crate::hide::minimise_app(Some(class), &pids, name)
}

#[cfg(not(target_os = "linux"))]
fn minimise_running(_key: &QuitKey, _class: &str, _name: &str) -> Result<&'static str, String> {
    Err("bad_command: minimising an app needs Linux".into())
}

/// The key for the desktop entry `id` with the file text `entry`.
pub fn quit_key(id: &str, entry: &str) -> QuitKey {
    let exec = entry.lines().find_map(|l| l.strip_prefix("Exec=")).unwrap_or_default();
    // The program is the first word that is not `env` or a `VAR=value` word
    // (user entries start that way). Only that word counts: a /snap/bin
    // path among the arguments names something else.
    let program = exec
        .split_whitespace()
        .find(|w| !(w.rsplit('/').next() == Some("env") || (w.contains('=') && !w.starts_with('/'))));
    let part = |s: &str| !s.is_empty() && s.chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_');
    if let Some(command) = program.and_then(|w| w.strip_prefix("/snap/bin/")) {
        let (snap, app) = command.split_once('.').unwrap_or((command, command));
        if part(snap) && part(app) {
            return QuitKey::Snap {
                snap: snap.to_string(),
                app: app.to_string(),
            };
        }
    }
    QuitKey::DesktopId(id.to_string())
}

/// Whether the last part of a process's cgroup path belongs to `key`.
pub fn in_quit_group(unit: &str, key: &QuitKey) -> bool {
    match key {
        // Exactly `snap.<snap>.<app>-<uuid>.scope`, read from the right:
        // `snap.suite.editor-beta-<uuid>.scope` is another command, and any
        // other form of the name is not ours to guess at.
        QuitKey::Snap { snap, app } => unit
            .strip_prefix("snap.")
            .and_then(|u| u.strip_suffix(".scope"))
            .and_then(|u| u.len().checked_sub(37).map(|at| u.split_at(at)))
            .is_some_and(|(name, id)| id.strip_prefix('-').is_some_and(scope_uuid) && name == format!("{snap}.{app}")),
        QuitKey::DesktopId(id) => {
            // systemd writes `-` inside a unit name part as `\x2d`.
            let escaped = id.replace('-', "\\x2d");
            let Some(rest) = unit.strip_prefix("app-") else {
                return false;
            };
            let rest = rest.strip_prefix("gnome-").unwrap_or(rest);
            [id.as_str(), escaped.as_str()].iter().any(|want| {
                rest.strip_prefix(want).is_some_and(|tail| {
                    tail == ".service"
                        || tail.starts_with('@')
                        || tail
                            .strip_prefix('-')
                            .and_then(|t| t.strip_suffix(".scope"))
                            .is_some_and(|n| !n.is_empty() && n.chars().all(|c| c.is_ascii_digit()))
                })
            })
        }
    }
}

/// The id snapd gives a scope: 8-4-4-4-12 lower-case hex digits.
fn scope_uuid(id: &str) -> bool {
    let parts: Vec<&str> = id.split('-').collect();
    parts.len() == 5
        && parts.iter().map(|p| p.len()).eq([8, 4, 4, 4, 12])
        && id.chars().all(|c| c == '-' || matches!(c, '0'..='9' | 'a'..='f'))
}

/// One process of this user, as read from /proc.
#[derive(Debug, Clone, PartialEq)]
pub struct Proc {
    pub pid: u32,
    pub ppid: u32,
    /// Basename of the executable.
    pub exe: String,
    /// The command line has a `--type=` word (a browser's helper process).
    pub helper: bool,
    /// Last part of the cgroup path.
    pub unit: String,
}

/// The processes to ask: in the app's group, not a shell wrapper, crash
/// handler or helper, and with no such process anywhere above them (the
/// walk goes through wrappers and helpers too). Never `me`.
pub fn quit_targets(procs: &[Proc], key: &QuitKey, me: u32) -> Vec<u32> {
    let wrapper = |exe: &str| matches!(exe, "bash" | "sh" | "dash" | "env" | "snap" | "") || exe.contains("crashpad");
    let group: Vec<&Proc> = procs
        .iter()
        .filter(|p| p.pid > 1 && in_quit_group(&p.unit, key))
        .collect();
    let main = |p: &Proc| p.pid != me && !p.helper && !wrapper(&p.exe);
    let below_a_main = |p: &Proc| {
        let mut at = p.ppid;
        // Bounded: a /proc snapshot can hold a stale loop.
        for _ in 0..64 {
            match group.iter().find(|q| q.pid == at) {
                Some(q) if main(q) => return true,
                Some(q) => at = q.ppid,
                None => return false,
            }
        }
        true
    };
    group
        .iter()
        .filter(|p| main(p) && !below_a_main(p))
        .map(|p| p.pid)
        .collect()
}

/// Ask the one running instance behind `key` to quit. More than one is not
/// guessed at: nothing is signalled.
#[cfg(target_os = "linux")]
fn quit_running(key: &QuitKey, name: &str) -> Result<&'static str, String> {
    let procs = running();
    let pid = match quit_targets(&procs, key, std::process::id())[..] {
        [] => return Err(format!("unknown_app: {name} is not running")),
        [pid] => pid,
        _ => {
            return Err(format!(
                "bad_command: more than one {name} is running, so none was closed"
            ));
        }
    };
    let seen = procs
        .iter()
        .find(|p| p.pid == pid)
        .ok_or("bad_command: process list changed")?;
    // A handle on the process itself: a pid reused between the look and the
    // signal cannot receive it.
    // SAFETY: pidfd_open(2) with a pid and no flags; the result is checked.
    let fd = unsafe { libc::syscall(libc::SYS_pidfd_open, pid as libc::pid_t, 0) } as libc::c_int;
    if fd < 0 {
        return Err(format!("unknown_app: {name} is not running"));
    }
    // Still the same process now that the handle pins it?
    let same = read_proc(pid, &std::path::PathBuf::from(format!("/proc/{pid}"))).is_some_and(|now| now == *seen);
    // A media player that offers its own Quit (MPRIS) is asked that way:
    // Spotify ignores SIGTERM (round 74: 10 of 10 stayed open; MPRIS Quit
    // closed it 19 of 19, median 64 ms). One request either way.
    // One deadline from before the bus is opened: a connection that stalls
    // (authentication, say) and then succeeds or fails late sends nothing.
    let deadline = std::time::Instant::now() + MPRIS_FIND;
    let player = if same {
        match connect_within(mpris_bus, std::time::Instant::now, deadline) {
            Err(Late) => Some((None, Player::Expired)),
            Ok(Some(conn)) => {
                let found = mpris_player_of(&conn, pid, deadline);
                Some((Some(conn), found))
            }
            Ok(None) => None, // no bus, promptly: the usual SIGTERM
        }
    } else {
        None
    };
    if let Some((_, Player::Expired)) = player {
        // SAFETY: closing the descriptor opened above, once.
        unsafe { libc::close(fd) };
        return Err(format!(
            "bad_command: could not check how to close {name} in time, so nothing was sent"
        ));
    }
    if let Some((Some(conn), Player::Quit(unique))) = player {
        mpris_quit(&conn, &unique);
        // Whatever the reply (it may be lost if the player exits first),
        // the pinned process is the evidence. Never followed by a SIGTERM.
        let exited = pidfd_exited(fd, QUIT_SEEN);
        // SAFETY: closing the descriptor opened above, once.
        unsafe { libc::close(fd) };
        return Ok(if exited { "mpris-quit-exited" } else { "mpris-quit-open" });
    }
    // SIGTERM only: the app closes its own windows and may ask about
    // unsaved work. Nothing here ever forces it.
    // SAFETY: pidfd_send_signal(2) on the descriptor opened above.
    let send = || unsafe {
        libc::syscall(
            libc::SYS_pidfd_send_signal,
            fd,
            libc::SIGTERM,
            std::ptr::null::<libc::siginfo_t>(),
            0,
        )
    };
    let sent = same && send() == 0;
    // Evidence, not a claim: the pidfd turns readable when that very process
    // has exited. A short look only; an app asking about unsaved work stays.
    let exited = sent && pidfd_exited(fd, QUIT_SEEN);
    // SAFETY: closing the descriptor opened above, once.
    unsafe { libc::close(fd) };
    match (sent, exited) {
        (true, true) => Ok("sigterm-exited"),
        (true, false) => Ok("sigterm-open"),
        _ => Err(format!("bad_command: {name} did not take the request to quit")),
    }
}

/// How long a quit waits to see the app exit before it reports that the app
/// is still open. Most apps close in well under this; one that asks "save
/// changes?" stays, and is reported as open, never as quit.
#[cfg(target_os = "linux")]
// Round 74: VS Code took 1.2 s (p95 1.26 s) to exit; browsers ~30 ms.
const QUIT_SEEN: std::time::Duration = std::time::Duration::from_millis(2500);
// Each D-Bus call while choosing a player: discovery stays far inside the
// brain's 30 s acknowledgement wait even with a stalled player.
#[cfg(target_os = "linux")]
const MPRIS_FIND: std::time::Duration = std::time::Duration::from_millis(1500);
#[cfg(target_os = "linux")]
const MPRIS_CALL: std::time::Duration = std::time::Duration::from_millis(300);

/// The session bus with a short bound on every call: a player that does
/// not answer can never hold a quit past the brain's acknowledgement wait
/// (Codex on #993).
#[cfg(target_os = "linux")]
fn mpris_bus() -> Option<zbus::blocking::Connection> {
    zbus::blocking::connection::Builder::session()
        .ok()?
        .method_timeout(MPRIS_CALL)
        .build()
        .ok()
}

/// The deadline passed: nothing may be sent.
#[derive(Debug, PartialEq)]
pub struct Late;

/// Open a connection, judged against `deadline` once it returns: a late
/// success or a late failure is `Err` (nothing may be sent); a prompt
/// failure is `Ok(None)` (the usual path).
pub fn connect_within<C>(
    connect: impl FnOnce() -> Option<C>,
    mut now: impl FnMut() -> std::time::Instant,
    deadline: std::time::Instant,
) -> Result<Option<C>, Late> {
    let conn = connect();
    if now() >= deadline { Err(Late) } else { Ok(conn) }
}

/// What choosing a player found before the deadline.
#[derive(Debug, PartialEq)]
pub enum Player {
    /// The unique bus name of the app's own player, which can quit.
    Quit(String),
    /// No such player: the app gets SIGTERM.
    None,
    /// The deadline passed while looking: nothing is sent at all.
    Expired,
}

/// Choose the one player whose owning process is exactly `pid` and that
/// says it can quit, all within `deadline` (one deadline for the whole
/// discovery, checked before every call and once more at the end).
/// `owner(name)` gives a well-known name's unique name and its pid;
/// `quits(unique)` reads CanQuit. A well-known name handed to another
/// instance never gets the Quit (the unique name does), and a player run by
/// some other process (one started from an editor's terminal, say) is never
/// taken for the app.
pub fn choose_player(
    names: &[String],
    pid: u32,
    mut owner: impl FnMut(&str) -> Option<(String, u32)>,
    mut quits: impl FnMut(&str) -> bool,
    mut now: impl FnMut() -> std::time::Instant,
    deadline: std::time::Instant,
) -> Player {
    let mut mine: Vec<String> = Vec::new();
    for n in names.iter().filter(|n| n.starts_with("org.mpris.MediaPlayer2.")) {
        if now() >= deadline {
            return Player::Expired;
        }
        // Owner first, so an unrelated player is never asked anything more.
        if let Some((unique, p)) = owner(n)
            && p == pid
            && !mine.contains(&unique)
        {
            mine.push(unique);
        }
    }
    let [one] = &mine[..] else {
        return if now() >= deadline {
            Player::Expired
        } else {
            Player::None
        };
    };
    if now() >= deadline {
        return Player::Expired;
    }
    // A browser playing a video registers as a player with CanQuit false
    // and ignores Quit (round 75: Brave 0 of 5): it gets SIGTERM instead.
    let can = quits(one);
    if now() >= deadline {
        Player::Expired
    } else if can {
        Player::Quit(one.clone())
    } else {
        Player::None
    }
}

/// [`choose_player`] on the session bus, for the app behind `pid`.
#[cfg(target_os = "linux")]
fn mpris_player_of(conn: &zbus::blocking::Connection, pid: u32, deadline: std::time::Instant) -> Player {
    let dbus = |method: &str, arg: &str| {
        conn.call_method(
            Some("org.freedesktop.DBus"),
            "/org/freedesktop/DBus",
            Some("org.freedesktop.DBus"),
            method,
            &(arg,),
        )
        .ok()
    };
    let names: Vec<String> = match conn
        .call_method(
            Some("org.freedesktop.DBus"),
            "/org/freedesktop/DBus",
            Some("org.freedesktop.DBus"),
            "ListNames",
            &(),
        )
        .ok()
        .and_then(|r| r.body().deserialize().ok())
    {
        Some(n) => n,
        None if std::time::Instant::now() >= deadline => return Player::Expired,
        None => return Player::None,
    };
    choose_player(
        &names,
        pid,
        |n| {
            let unique: String = dbus("GetNameOwner", n)?.body().deserialize().ok()?;
            let p: u32 = dbus("GetConnectionUnixProcessID", &unique)?.body().deserialize().ok()?;
            Some((unique, p))
        },
        |u| can_quit(conn, u),
        std::time::Instant::now,
        deadline,
    )
}

/// The player's own MPRIS `CanQuit` property; false when unreadable.
#[cfg(target_os = "linux")]
fn can_quit(conn: &zbus::blocking::Connection, bus: &str) -> bool {
    conn.call_method(
        Some(bus),
        "/org/mpris/MediaPlayer2",
        Some("org.freedesktop.DBus.Properties"),
        "Get",
        &("org.mpris.MediaPlayer2", "CanQuit"),
    )
    .ok()
    .and_then(|r| r.body().deserialize::<zbus::zvariant::OwnedValue>().ok())
    .and_then(|v| bool::try_from(v).ok())
    .unwrap_or(false)
}

/// MPRIS `Quit` to that one connection. Sent once; its reply is not the
/// evidence (a player may exit before answering), the pidfd is.
#[cfg(target_os = "linux")]
fn mpris_quit(conn: &zbus::blocking::Connection, unique: &str) {
    let _ = conn.call_method(
        Some(unique),
        "/org/mpris/MediaPlayer2",
        Some("org.mpris.MediaPlayer2"),
        "Quit",
        &(),
    );
}

/// True once the process behind `fd` (a pidfd) has exited, within `wait`.
#[cfg(target_os = "linux")]
fn pidfd_exited(fd: libc::c_int, wait: std::time::Duration) -> bool {
    let end = std::time::Instant::now() + wait;
    loop {
        let left = end.saturating_duration_since(std::time::Instant::now());
        let mut p = libc::pollfd {
            fd,
            events: libc::POLLIN,
            revents: 0,
        };
        // SAFETY: one valid pollfd for the descriptor the caller holds open.
        let n = unsafe { libc::poll(&mut p, 1, left.as_millis().min(i32::MAX as u128) as libc::c_int) };
        if n > 0 {
            return p.revents & libc::POLLIN != 0;
        }
        if n == 0 || left.is_zero() {
            return false;
        }
        // EINTR: look again until the deadline.
        if std::io::Error::last_os_error().kind() != std::io::ErrorKind::Interrupted {
            return false;
        }
    }
}

#[cfg(not(target_os = "linux"))]
fn quit_running(_key: &QuitKey, _name: &str) -> Result<&'static str, String> {
    Err("bad_command: quitting an app needs Linux".into())
}

/// This user's processes. Unreadable entries are skipped.
#[cfg(target_os = "linux")]
fn running() -> Vec<Proc> {
    let Ok(dir) = std::fs::read_dir("/proc") else {
        return Vec::new();
    };
    dir.flatten()
        .filter_map(|e| read_proc(e.file_name().to_str()?.parse().ok()?, &e.path()))
        .collect()
}

/// One /proc entry, or None when it is gone, unreadable or another user's.
#[cfg(target_os = "linux")]
fn read_proc(pid: u32, base: &Path) -> Option<Proc> {
    use std::os::unix::fs::MetadataExt;
    // SAFETY: getuid(2) has no failure mode.
    let uid = unsafe { libc::getuid() };
    if std::fs::metadata(base).ok()?.uid() != uid {
        return None;
    }
    let stat = std::fs::read_to_string(base.join("stat")).ok()?;
    // "pid (comm) state ppid …": comm may hold spaces and brackets.
    let ppid = stat.rsplit_once(')')?.1.split_whitespace().nth(1)?.parse().ok()?;
    let exe = std::fs::read_link(base.join("exe"))
        .ok()
        .and_then(|p| p.file_name().map(|n| n.to_string_lossy().into_owned()))
        .unwrap_or_default();
    // Chromium rewrites its command line joined by spaces.
    let cmdline = std::fs::read(base.join("cmdline")).unwrap_or_default();
    let helper = String::from_utf8_lossy(&cmdline)
        .split(['\0', ' '])
        .any(|w| w.starts_with("--type="));
    let cgroup = std::fs::read_to_string(base.join("cgroup")).ok()?;
    let unit = cgroup.lines().last()?.rsplit('/').next()?.to_string();
    Some(Proc {
        pid,
        ppid,
        exe,
        helper,
        unit,
    })
}

#[cfg(test)]
mod tests {

    #[test]
    fn a_player_is_chosen_only_for_the_exact_pid_and_only_before_the_deadline() {
        use std::cell::Cell;
        use std::time::{Duration, Instant};
        let names: Vec<String> = [
            "org.mpris.MediaPlayer2.spotify",
            "org.mpris.MediaPlayer2.other",
            "org.x.Y",
        ]
        .map(String::from)
        .to_vec();
        let owners = |n: &str| match n {
            "org.mpris.MediaPlayer2.spotify" => Some((":1.5".to_string(), 10)),
            "org.mpris.MediaPlayer2.other" => Some((":1.9".to_string(), 20)),
            _ => None,
        };
        let t0 = Instant::now();
        let far = t0 + Duration::from_secs(60);
        // A fake clock that moves `step` per look.
        let clock = |step: u64| {
            let at = Cell::new(t0);
            move || {
                let now = at.get();
                at.set(now + Duration::from_millis(step));
                now
            }
        };
        assert_eq!(
            choose_player(&names, 10, owners, |_| true, clock(0), far),
            Player::Quit(":1.5".into())
        );
        // CanQuit false (a browser playing a video): SIGTERM instead.
        assert_eq!(
            choose_player(&names, 10, owners, |_| false, clock(0), far),
            Player::None
        );
        // A player of another process (below a terminal, say) is never asked.
        let mut asked = vec![];
        let r = choose_player(
            &names,
            30,
            owners,
            |u| {
                asked.push(u.to_string());
                true
            },
            clock(0),
            far,
        );
        assert_eq!(r, Player::None);
        assert!(asked.is_empty());
        // Deadline: a late match and a late empty result both send nothing.
        let soon = t0 + Duration::from_millis(250);
        assert_eq!(
            choose_player(&names, 10, owners, |_| true, clock(100), soon),
            Player::Expired
        );
        assert_eq!(
            choose_player(&names, 30, owners, |_| true, clock(130), soon),
            Player::Expired
        );
        // The bus itself: late success or late failure sends nothing; a
        // prompt failure takes the usual path.
        assert_eq!(
            connect_within(|| Some(1), || t0 + Duration::from_millis(300), soon),
            Err(Late)
        );
        assert_eq!(
            connect_within(|| None::<u8>, || t0 + Duration::from_millis(300), soon),
            Err(Late)
        );
        assert_eq!(connect_within(|| None::<u8>, || t0, soon), Ok(None));
        assert_eq!(connect_within(|| Some(1), || t0, soon), Ok(Some(1)));
        // CanQuit answered after the deadline: nothing either.
        assert_eq!(
            choose_player(&names, 10, owners, |_| true, clock(90), soon),
            Player::Expired
        );
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn quit_evidence_is_the_process_exit_seen_through_its_pidfd() {
        use std::process::Command;
        let open = |pid: u32| unsafe { libc::syscall(libc::SYS_pidfd_open, pid as libc::pid_t, 0) } as libc::c_int;
        // A process that ends: seen as exited well inside the wait.
        let mut quick = Command::new("true").spawn().unwrap();
        let fd = open(quick.id());
        let t = std::time::Instant::now();
        let seen = fd >= 0 && pidfd_exited(fd, std::time::Duration::from_millis(1500));
        assert!(seen && t.elapsed() < std::time::Duration::from_millis(1000));
        unsafe { libc::close(fd) };
        quick.wait().unwrap();
        // A process that stays (an app asking about unsaved work): reported
        // as still open at the deadline, never as quit.
        let mut stays = Command::new("sleep").arg("5").spawn().unwrap();
        let fd = open(stays.id());
        let t = std::time::Instant::now();
        assert!(fd >= 0 && !pidfd_exited(fd, std::time::Duration::from_millis(200)));
        assert!(t.elapsed() >= std::time::Duration::from_millis(190));
        unsafe { libc::close(fd) };
        stays.kill().unwrap();
        stays.wait().unwrap();
    }
    use super::*;

    #[test]
    fn the_window_class_is_the_entrys_own_or_the_whole_desktop_id() {
        assert_eq!(
            window_class("spotify_spotify", "Name=Spotify\nStartupWMClass=spotify\n"),
            "spotify"
        );
        assert_eq!(
            window_class("org.example.Code", "StartupWMClass=ExampleEditor\n"),
            "ExampleEditor"
        );
        assert_eq!(window_class("org.gnome.Nautilus", "Name=Files\n"), "org.gnome.Nautilus");
        assert_eq!(window_class("spotify", "StartupWMClass=\n"), "spotify");
    }

    fn snap(snap: &str, app: &str) -> QuitKey {
        QuitKey::Snap {
            snap: snap.into(),
            app: app.into(),
        }
    }

    #[test]
    fn a_sibling_app_of_the_same_snap_and_a_worker_under_a_shell_are_left_alone() {
        // Codex on #703.
        let key = quit_key("suite_editor", "Exec=/snap/bin/suite.editor %U\n");
        assert_eq!(key, snap("suite", "editor"));
        let procs = [
            proc(
                10,
                1,
                "editor",
                false,
                "snap.suite.editor-b66831f7-5091-49da-9c79-1fe80766c7dc.scope",
            ),
            proc(
                11,
                10,
                "sh",
                false,
                "snap.suite.editor-b66831f7-5091-49da-9c79-1fe80766c7dc.scope",
            ),
            proc(
                12,
                11,
                "worker",
                false,
                "snap.suite.editor-b66831f7-5091-49da-9c79-1fe80766c7dc.scope",
            ),
            proc(
                13,
                1,
                "viewer",
                false,
                "snap.suite.viewer-b66831f7-5091-49da-9c79-1fe80766c7dc.scope",
            ),
        ];
        assert_eq!(quit_targets(&procs, &key, 1), vec![10]);
        // A /snap/bin path among the arguments is not the program.
        assert_eq!(
            quit_key("x", "Exec=/usr/bin/mytool --open /snap/bin/brave\n"),
            QuitKey::DesktopId("x".into())
        );
        assert_eq!(
            quit_key("x", "Exec=env A=1 B=/snap/bin/brave /usr/bin/mytool\n"),
            QuitKey::DesktopId("x".into())
        );
        // A sibling command whose name starts the same, running alone.
        let beta = [proc(
            13,
            1,
            "editor",
            false,
            "snap.suite.editor-beta-b66831f7-5091-49da-9c79-1fe80766c7dc.scope",
        )];
        assert!(quit_targets(&beta, &key, 1).is_empty());
        // A hyphenated command is found by its full name.
        let hyphen = quit_key("s", "Exec=/snap/bin/suite.editor-beta %U\n");
        assert_eq!(quit_targets(&beta, &hyphen, 1), vec![13]);
        // Unfamiliar scope forms are refused.
        for odd in [
            "snap.suite.editor-1.scope",
            "snap.suite.editor.scope",
            "snap.suite.editor-B66831F7-5091-49DA-9C79-1FE80766C7DC.scope",
        ] {
            assert!(!in_quit_group(odd, &key), "{odd}");
        }
        // Two instances are two targets: the caller refuses to choose.
        let two = [
            proc(
                20,
                1,
                "editor",
                false,
                "snap.suite.editor-b66831f7-5091-49da-9c79-1fe80766c7dc.scope",
            ),
            proc(
                21,
                1,
                "editor",
                false,
                "snap.suite.editor-0ddba11a-5091-49da-9c79-1fe80766c7dc.scope",
            ),
        ];
        assert_eq!(quit_targets(&two, &key, 1).len(), 2);
    }

    fn proc(pid: u32, ppid: u32, exe: &str, helper: bool, unit: &str) -> Proc {
        Proc {
            pid,
            ppid,
            exe: exe.into(),
            helper,
            unit: unit.into(),
        }
    }

    #[test]
    fn a_snap_is_found_by_its_scope_even_behind_env() {
        let user = "[Desktop Entry]\nExec=/usr/bin/env ACCESSIBILITY_ENABLED=1 /snap/bin/brave --flag %U\n";
        assert_eq!(quit_key("brave_brave", user), snap("brave", "brave"));
        assert_eq!(
            quit_key("brave_brave", "Exec=/snap/bin/brave %U\n"),
            snap("brave", "brave")
        );
        assert_eq!(
            quit_key("org.gnome.Nautilus", "Exec=nautilus --new-window %U\n"),
            QuitKey::DesktopId("org.gnome.Nautilus".into())
        );
        let brave = snap("brave", "brave");
        assert!(in_quit_group(
            "snap.brave.brave-b66831f7-5091-49da-9c79-1fe80766c7dc.scope",
            &brave
        ));
        for other in [
            "snap.brave-beta.brave-1.scope",
            "snap.bravery.x-1.scope",
            "snap.brave.brave.service.d",
            "app-brave-1.scope",
        ] {
            assert!(!in_quit_group(other, &brave), "{other}");
        }
    }

    #[test]
    fn a_desktop_app_is_found_by_its_app_unit() {
        let ghostty = QuitKey::DesktopId("com.mitchellh.ghostty".into());
        assert!(in_quit_group("app-com.mitchellh.ghostty.service", &ghostty));
        assert!(in_quit_group("app-gnome-com.mitchellh.ghostty-4711.scope", &ghostty));
        assert!(in_quit_group("app-com.mitchellh.ghostty-4711.scope", &ghostty));
        let dashed = QuitKey::DesktopId("org.gnome.font-viewer".into());
        assert!(in_quit_group("app-gnome-org.gnome.font\\x2dviewer-9.scope", &dashed));
        for other in [
            "app-com.mitchellh.ghostty2-1.scope",
            "app-com.mitchellh.ghostty-x.scope",
            "app-org.chromium.Chromium-47900.scope",
            "session-2.scope",
            "",
        ] {
            assert!(!in_quit_group(other, &ghostty), "{other}");
        }
    }

    #[test]
    fn only_the_browser_process_is_asked_to_quit() {
        // The ThinkPad's Brave, 18 Dec: a bash wrapper, the browser, crash
        // handlers reparented to systemd, then helpers with --type=.
        let scope = "snap.brave.brave-b66831f7-5091-49da-9c79-1fe80766c7dc.scope";
        let procs = [
            proc(106618, 6268, "bash", false, scope),
            proc(106680, 106618, "brave", false, scope),
            proc(106682, 1875, "chrome_crashpad_handler", false, scope),
            proc(106697, 106680, "brave", true, scope),
            proc(106700, 106697, "brave", true, scope),
            proc(200, 1875, "ghostty", false, "app-com.mitchellh.ghostty.service"),
            proc(300, 1875, "brave", false, "session-2.scope"),
        ];
        let key = snap("brave", "brave");
        assert_eq!(quit_targets(&procs, &key, 1), vec![106680]);
        // Never this process, even if it somehow sat in the group.
        assert!(quit_targets(&procs, &key, 106680).is_empty());
        assert!(quit_targets(&procs, &snap("spotify", "spotify"), 1).is_empty());
        // A child that is a main process too (no --type=) is left to its parent.
        let nested = [
            proc(10, 1, "app", false, "app-x-1.scope"),
            proc(11, 10, "app", false, "app-x-1.scope"),
        ];
        assert_eq!(quit_targets(&nested, &QuitKey::DesktopId("x".into()), 1), vec![10]);
    }

    const FILES: &str = "[Desktop Entry]\nType=Application\nName=Files\nName[es]=Archivos\nGenericName=File Manager\nExec=nautilus --new-window %U\nIcon=org.gnome.Nautilus\n\n[Desktop Action new-window]\nName=New Window\nExec=nautilus --new-window\n";

    fn app(id: &str, text: &str) -> App {
        parse_entry(id, Path::new("/x.desktop"), text).unwrap()
    }

    #[test]
    fn parses_names_and_skips_hidden_entries() {
        let a = app("org.gnome.Nautilus", FILES);
        for n in ["org.gnome.nautilus", "files", "nautilus", "archivos", "file manager"] {
            assert!(a.names.iter().any(|x| x == n), "{n} missing from {:?}", a.names);
        }
        // An action's Name is not the app's name.
        assert!(!a.names.iter().any(|x| x == "new window"));
        let hidden = "[Desktop Entry]\nType=Application\nName=X\nNoDisplay=true\nExec=x\n";
        assert!(parse_entry("x", Path::new("/x"), hidden).is_none());
        let link = "[Desktop Entry]\nType=Link\nName=Docs\nURL=https://example.com\n";
        assert!(parse_entry("docs", Path::new("/x"), link).is_none());
        let quoted = "[Desktop Entry]\nType=Application\nName=Code\nExec=\"/usr/share/code/code\" --unity-launch %F\n";
        assert!(app("code", quoted).names.iter().any(|x| x == "code"));
    }

    #[test]
    fn resolves_apps_folders_and_refuses_guesses() {
        let home = Path::new("/home/u");
        let dirs = parse_user_dirs(
            "# comment\nXDG_DOWNLOAD_DIR=\"$HOME/Downloads\"\nXDG_DOCUMENTS_DIR=\"$HOME/Documentos\"\nXDG_PUBLICSHARE_DIR=\"$HOME\"\n",
            home,
        );
        assert_eq!(dirs.len(), 2, "a dir set to $HOME is disabled");
        let f = folders(home, &dirs);
        let spotify = app(
            "spotify",
            "[Desktop Entry]\nType=Application\nName=Spotify\nExec=spotify %U\n",
        );
        let files = app("org.gnome.Nautilus", FILES);
        let apps = vec![files.clone(), spotify.clone()];
        assert_eq!(resolve("Spotify", &apps, &f).unwrap(), Target::App(spotify));
        assert_eq!(resolve(" \"files\" ", &apps, &f).unwrap(), Target::App(files.clone()));
        assert_eq!(
            resolve("org.gnome.Nautilus.desktop", &apps, &f).unwrap(),
            Target::App(files)
        );
        assert_eq!(
            resolve("Downloads", &apps, &f).unwrap(),
            Target::Folder(home.join("Downloads"))
        );
        assert_eq!(
            resolve("download", &apps, &f).unwrap(),
            Target::Folder(home.join("Downloads"))
        );
        assert_eq!(
            resolve("Documentos", &apps, &f).unwrap(),
            Target::Folder(home.join("Documentos"))
        );
        assert_eq!(resolve("home", &apps, &f).unwrap(), Target::Folder(home.to_path_buf()));
        assert!(resolve("Spotif", &apps, &f).unwrap_err().starts_with("unknown_app"));
        assert!(resolve("", &apps, &f).unwrap_err().starts_with("bad_command"));
        // Two different apps answering to one name: refused, not guessed.
        let editor = |id: &str| app(id, "[Desktop Entry]\nType=Application\nName=Text Editor\nExec=x\n");
        let two = vec![editor("org.gnome.TextEditor"), editor("org.kde.kate")];
        let err = resolve("text editor", &two, &f).unwrap_err();
        assert!(err.starts_with("ambiguous_app") && err.contains("org.kde.kate"));
        // The same id from two data dirs is one app.
        let same = vec![editor("org.gnome.TextEditor"), editor("org.gnome.TextEditor")];
        assert!(resolve("text editor", &same, &f).is_ok());
    }

    #[test]
    fn a_short_browser_name_finds_the_one_browser_that_holds_it() {
        let app = |id: &str, name: &str| App {
            id: id.into(),
            path: PathBuf::from(format!("/x/{id}.desktop")),
            names: vec![name.to_lowercase()],
            name: name.into(),
        };
        let browser = |name: &str| {
            format!(
                "[Desktop Entry]\nType=Application\nName={name}\nMimeType=x-scheme-handler/https;\nCategories=Network;WebBrowser;\nExec=/usr/bin/x %U\n"
            )
        };
        let other = |name: &str| {
            format!("[Desktop Entry]\nType=Application\nName={name}\nCategories=Utility;\nExec=/usr/bin/x\n")
        };
        let apps = vec![
            app("google-chrome", "Google Chrome"),
            app("chrome-remote", "Chrome Remote Desktop"),
            app("firefox_firefox", "Firefox Web Browser"),
            app("org.gnome.Calculator", "Calculator"),
        ];
        let read = |a: &App| {
            if a.id == "chrome-remote" || a.id.contains("Calculator") {
                other(&a.name)
            } else {
                browser(&a.name)
            }
        };
        let id = |found: Option<App>| found.map(|a| a.id);
        assert_eq!(id(browser_by_word("Chrome", &apps, read)), Some("google-chrome".into()));
        assert_eq!(
            id(browser_by_word("\"chrome\"", &apps, read)),
            Some("google-chrome".into())
        );
        // Whole words only, and only web browsers.
        assert!(browser_by_word("Chrom", &apps, read).is_none());
        assert!(browser_by_word("Calculator", &apps, read).is_none());
        assert!(browser_by_word("", &apps, read).is_none());
        // Two browsers holding the word: no guess.
        let mut two = apps.clone();
        two.push(app("chrome-beta", "Google Chrome Beta"));
        assert!(browser_by_word("Chrome", &two, read).is_none());
        assert_eq!(
            id(browser_by_word("Chrome Beta", &two, read)),
            Some("chrome-beta".into())
        );
        // A stale index (Codex on #803): the entry was renamed in place,
        // hidden, or is gone. What the file says now decides.
        let renamed = |a: &App| {
            if a.id == "google-chrome" {
                browser("Other Browser")
            } else {
                read(a)
            }
        };
        assert!(browser_by_word("Chrome", &apps, renamed).is_none());
        assert_eq!(
            id(browser_by_word("Other", &apps, renamed)),
            Some("google-chrome".into())
        );
        let hidden = |a: &App| {
            if a.id == "google-chrome" {
                format!("{}NoDisplay=true\n", browser("Google Chrome"))
            } else {
                read(a)
            }
        };
        assert!(browser_by_word("Chrome", &apps, hidden).is_none());
        let gone = |a: &App| {
            if a.id == "google-chrome" {
                String::new()
            } else {
                read(a)
            }
        };
        assert!(browser_by_word("Chrome", &apps, gone).is_none());
    }

    #[test]
    fn only_a_web_browser_entry_takes_an_address() {
        let entry = |mime: &str, cats: &str, exec: &str| {
            format!(
                "[Desktop Entry]\nType=Application\nName=X\nMimeType={mime}\nCategories={cats}\nExec={exec}\n\n[Desktop Action new-window]\nExec=/snap/bin/x --new-window %u\n"
            )
        };
        let https = "text/html;x-scheme-handler/http;x-scheme-handler/https;";
        assert!(takes_web_address(&entry(
            https,
            "Network;WebBrowser;",
            "/snap/bin/firefox %u"
        )));
        assert!(takes_web_address(&entry(
            https,
            "Network;WebBrowser;",
            "/usr/bin/env A=1 /snap/bin/brave --flag %U"
        )));
        // Registered for https links, but not a browser.
        assert!(!takes_web_address(&entry(https, "Utility;", "chatgpt %U")));
        // A browser entry with no place for an address (only its action has one).
        assert!(!takes_web_address(&entry(
            https,
            "Network;WebBrowser;",
            "/usr/bin/false"
        )));
        // Not an https handler.
        assert!(!takes_web_address(&entry(
            "text/html;",
            "Network;WebBrowser;",
            "/usr/bin/x %u"
        )));
        assert!(!takes_web_address(""));
    }

    #[test]
    fn gio_supports_app_only_launches() {
        use freefall_client_core::backend::Launcher;
        assert!(GioLauncher::default().supports_app_only());
    }

    #[cfg(unix)]
    #[test]
    fn a_slow_helper_is_given_up_on_at_the_deadline() {
        use std::time::{Duration, Instant};
        assert_eq!(
            helper_output("sh", &["-c", "echo hello"], Duration::from_secs(2)).as_deref(),
            Some("hello\n")
        );
        assert_eq!(
            helper_output("sh", &["-c", "echo no; exit 3"], Duration::from_secs(2)),
            None
        );
        assert_eq!(
            helper_output("no-such-helper-xyz", &[], Duration::from_millis(50)),
            None
        );
        let t0 = Instant::now();
        assert_eq!(
            helper_output("sh", &["-c", "sleep 5; echo late"], Duration::from_millis(100)),
            None
        );
        assert!(t0.elapsed() < Duration::from_secs(2), "{:?}", t0.elapsed());
    }

    #[test]
    fn brave_is_the_default_only_when_the_first_line_names_it() {
        let head = "Default application for \u{201c}x-scheme-handler/https\u{201d}: ";
        assert!(default_is_brave(&format!(
            "{head}brave_brave.desktop\nRegistered applications:\n\tfirefox.desktop\n"
        )));
        assert!(default_is_brave(&format!("{head}brave-browser.desktop\n")));
        assert!(!default_is_brave(&format!(
            "{head}firefox_firefox.desktop\nRegistered applications:\n\tbrave_brave.desktop\n"
        )));
        assert!(!default_is_brave(
            "No default applications for \u{201c}x-scheme-handler/https\u{201d}\n"
        ));
        assert!(!default_is_brave(""));
    }

    #[test]
    fn only_a_plain_https_address_is_a_web_address() {
        for ok in [
            "https://x.com/home",
            "https://www.youtube.com/",
            "https://web.whatsapp.com",
            "https://a.b/c?d=e&f=%20#g",
        ] {
            assert!(web_url(ok), "{ok}");
        }
        for bad in [
            "http://x.com",
            "https://",
            "https://localhost/",
            concat!("https://user", "@", "x.com/"),
            "https://x.com:8443/",
            "https://x.com/a b",
            "https://-x.com/",
            "https://x..com/",
            "https://x.com/\u{7}",
            "https://x.com/'a'",
            "file:///etc/passwd",
            "x.com",
        ] {
            assert!(!web_url(bad), "{bad}");
        }
        assert!(!web_url(&format!("https://x.com/{}", "a".repeat(200))));
    }

    #[test]
    fn only_advertise_a_visible_brave_snap() {
        let root = std::env::temp_dir().join(format!("ff-brave-{}", std::process::id()));
        let dirs = [root.join("user"), root.join("system")];
        for dir in &dirs {
            std::fs::create_dir_all(dir).unwrap();
        }
        let entry = "[Desktop Entry]\nType=Application\nName=Brave Web Browser\nExec=brave-browser\n";
        std::fs::write(dirs[1].join("brave-browser.desktop"), entry).unwrap();
        assert!(!has_brave_snap(&dirs));
        std::fs::write(dirs[1].join("brave_brave.desktop"), entry).unwrap();
        assert!(has_brave_snap(&dirs));
        std::fs::write(dirs[0].join("brave_brave.desktop"), format!("{entry}Hidden=true\n")).unwrap();
        assert!(!has_brave_snap(&dirs));
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn app_only_queries_exclude_xdg_folders_without_reserving_a_suffix() {
        let home = Path::new("/home/u");
        let spotify = app(
            "com.spotify.Client",
            "[Desktop Entry]\nType=Application\nName=Spotify\n",
        );
        let apps = [spotify.clone()];
        for name in ["Spotify", "Spotify.desktop"] {
            let path = home.join(name);
            let f = folders(home, &[("music".into(), path.clone())]);
            assert_eq!(
                resolve_scoped(name, &apps, &f, OpenScope::Normal).unwrap(),
                Target::Folder(path)
            );
            assert_eq!(
                resolve_scoped("Spotify", &apps, &f, OpenScope::AppOnly).unwrap(),
                Target::App(spotify.clone())
            );
            assert!(
                resolve_scoped("Spotify", &[], &f, OpenScope::AppOnly)
                    .unwrap_err()
                    .starts_with("unknown_app")
            );
        }
    }

    #[test]
    fn plain_private_open_ignores_folders_and_new_package_aliases() {
        let native = app("chromium", "[Desktop Entry]\nType=Application\nName=Chromium\n");
        let snap = app(
            "chromium_chromium",
            "[Desktop Entry]\nType=Application\nName=Chromium Web Browser\nExec=env chromium\n",
        );
        let apps = [native.clone(), snap];
        let folders = [("chromium".into(), PathBuf::from("/home/u/Chromium"))];
        assert_eq!(
            resolve_scoped("Chromium", &apps, &folders, OpenScope::Private).unwrap(),
            Target::App(native)
        );
        assert!(resolve_scoped("Chromium", &apps[1..], &folders, OpenScope::Private).is_err());
    }

    #[test]
    fn app_only_preserves_desktop_ids_with_commas() {
        let entry = "[Desktop Entry]\nType=Application\nName=Firefox\n";
        let apps = [app("Firefox, ESR", entry), app("org.mozilla.firefox", entry)];
        let err = resolve_scoped("Firefox", &apps, &[], OpenScope::AppOnly).unwrap_err();
        assert_eq!(err, r#"ambiguous_app: ["Firefox, ESR","org.mozilla.firefox"]"#);
    }

    #[test]
    fn app_only_choice_requires_the_exact_id_of_a_matching_installation() {
        let firefox = "[Desktop Entry]\nType=Application\nName=Firefox\n";
        let native = app("firefox", firefox);
        let flatpak = app("org.mozilla.firefox", firefox);
        let apps = [native.clone(), flatpak.clone(), app("other", FILES)];
        let f = [("firefox".into(), PathBuf::from("/home/u/Firefox"))];
        let choose = |q: &str| resolve_scoped(q, &apps, &f, OpenScope::AppOnly);
        assert!(choose("Firefox").unwrap_err().starts_with("ambiguous_app"));
        assert_eq!(choose("Firefox (firefox.desktop)").unwrap(), Target::App(native));
        assert_eq!(
            choose("Firefox (org.mozilla.firefox.desktop)").unwrap(),
            Target::App(flatpak)
        );
        for id in ["other", "missing", "FIREFOX"] {
            assert!(choose(&format!("Firefox ({id}.desktop)")).is_err());
        }
        for scope in [OpenScope::Normal, OpenScope::Private] {
            assert!(resolve_scoped("Firefox (firefox.desktop)", &apps, &f, scope).is_err());
        }
    }

    #[test]
    fn app_only_recognizes_the_packaged_browser_but_not_a_helper() {
        let entry = "[Desktop Entry]\nType=Application\nName=Chromium Web Browser\nExec=env BAMF_DESKTOP_FILE_HINT=x /snap/bin/chromium %U\n";
        let snap = app("chromium_chromium", entry);
        let helper = app("chromium_helper", entry);
        let mut apps = vec![helper];
        assert!(resolve_scoped("Chromium", &apps, &[], OpenScope::AppOnly).is_err());
        apps.push(snap.clone());
        assert_eq!(
            resolve_scoped("Chromium", &apps, &[], OpenScope::AppOnly).unwrap(),
            Target::App(snap.clone())
        );
        // A full-screen session opens the snap's main entry too, never the helper.
        assert_eq!(resolve("Chromium", &apps, &[]).unwrap(), Target::App(snap.clone()));
        apps.push(app("chromium", entry));
        assert!(
            resolve_scoped("Chromium", &apps, &[], OpenScope::AppOnly)
                .unwrap_err()
                .starts_with("ambiguous_app")
        );
    }

    #[test]
    fn brave_opens_from_a_snap_entry_with_an_env_wrapper() {
        // Sergio's override of the snap's entry, as found on the ThinkPad.
        let entry = "[Desktop Entry]\nType=Application\nName=Brave Web Browser\nExec=/usr/bin/env ACCESSIBILITY_ENABLED=1 /snap/bin/brave --force-renderer-accessibility %U\n";
        let brave = app("brave_brave", entry);
        let apps = [app("brave_helper", entry), brave.clone()];
        let folders = [("brave".into(), PathBuf::from("/fixture/Brave"))];
        let app_only = |entries: &[App]| resolve_scoped("Brave", entries, &folders, OpenScope::AppOnly);
        assert!(app_only(&apps[..1]).is_err()); // neither the helper nor the folder
        assert_eq!(app_only(&apps).unwrap(), Target::App(brave.clone()));
        assert_eq!(resolve("Brave", &apps, &[]).unwrap(), Target::App(brave.clone()));
        assert_eq!(
            resolve("brave web browser", &apps[1..], &[]).unwrap(),
            Target::App(brave)
        );
        assert!(resolve_scoped("Brave", &apps, &[], OpenScope::Private).is_err());
    }

    #[test]
    fn app_only_falls_back_to_the_exact_firefox_esr_id() {
        let entry = "[Desktop Entry]\nType=Application\nName=Firefox ESR\nExec=/usr/lib/firefox-esr/firefox-esr %u\n";
        let mut apps = vec![app("firefox-esr-helper", entry)];
        assert!(resolve_scoped("Firefox", &apps, &[], OpenScope::AppOnly).is_err());
        let esr = app("firefox-esr", entry);
        apps.push(esr.clone());
        assert_eq!(
            resolve_scoped("Firefox", &apps, &[], OpenScope::AppOnly).unwrap(),
            Target::App(esr)
        );
        assert!(resolve("Firefox", &apps, &[]).is_err());
        assert!(resolve_scoped("Firefox", &apps, &[], OpenScope::Private).is_err());
        let regular = app("firefox", "[Desktop Entry]\nType=Application\nName=Firefox\n");
        apps.push(regular.clone());
        assert_eq!(
            resolve_scoped("Firefox", &apps, &[], OpenScope::AppOnly).unwrap(),
            Target::App(regular)
        );
    }

    #[test]
    fn app_dirs_follow_xdg_and_ids_use_dashes() {
        let home = Path::new("/home/u");
        assert_eq!(
            app_dirs(home, None, None),
            vec![
                PathBuf::from("/home/u/.local/share/applications"),
                PathBuf::from("/usr/local/share/applications"),
                PathBuf::from("/usr/share/applications"),
            ]
        );
        assert_eq!(
            app_dirs(home, Some("/d"), Some("/a::/b")),
            vec![
                PathBuf::from("/d/applications"),
                PathBuf::from("/a/applications"),
                PathBuf::from("/b/applications"),
            ]
        );
        let tmp = std::env::temp_dir().join(format!("ff-apps-{}", std::process::id()));
        std::fs::create_dir_all(tmp.join("kde")).unwrap();
        std::fs::write(
            tmp.join("kde/kate.desktop"),
            "[Desktop Entry]\nType=Application\nName=Kate\nExec=kate\n",
        )
        .unwrap();
        std::fs::write(tmp.join("notes.txt"), "not an entry").unwrap();
        let apps = load_apps(std::slice::from_ref(&tmp));
        std::fs::remove_dir_all(&tmp).unwrap();
        assert_eq!(apps.len(), 1);
        assert_eq!(apps[0].id, "kde-kate");
    }

    #[test]
    fn the_first_entry_for_an_id_wins_even_when_hidden() {
        let root = std::env::temp_dir().join(format!("cachivache-apps-{}", std::process::id()));
        let (user, system) = (root.join("user"), root.join("system"));
        std::fs::create_dir_all(user.join("kde")).unwrap();
        std::fs::create_dir_all(system.join("kde")).unwrap();
        let entry =
            |name: &str, extra: &str| format!("[Desktop Entry]\nType=Application\nName={name}\nExec={name}\n{extra}");
        // A user override renames one app and hides another.
        std::fs::write(system.join("org.example.Old.desktop"), entry("Oldname", "")).unwrap();
        std::fs::write(user.join("org.example.Old.desktop"), entry("Newname", "")).unwrap();
        std::fs::write(system.join("org.example.Gone.desktop"), entry("Gone", "")).unwrap();
        std::fs::write(user.join("org.example.Gone.desktop"), entry("Gone", "Hidden=true\n")).unwrap();
        // Subfolder ids (kde-x) match top-level ones too.
        std::fs::write(system.join("kde/x.desktop"), entry("Konx", "")).unwrap();
        std::fs::write(user.join("kde-x.desktop"), entry("Konx", "NoDisplay=true\n")).unwrap();
        let apps = load_apps(&[user, system]);
        std::fs::remove_dir_all(&root).unwrap();
        let names: Vec<&str> = apps.iter().map(|a| a.name.as_str()).collect();
        assert_eq!(names, vec!["Newname"]);
        assert!(matches!(resolve("oldname", &apps, &[]), Err(e) if e.starts_with("unknown_app")));
        assert!(matches!(resolve("gone", &apps, &[]), Err(e) if e.starts_with("unknown_app")));
    }

    #[test]
    fn launches_are_confirmed_failed_or_unconfirmed() {
        use std::time::Duration;
        let sh = |script: &str, wait_ms: u64| {
            run_helper("sh", &["-c".into(), script.into()], Duration::from_millis(wait_ms))
        };
        assert_eq!(sh("exit 0", 2000), Ok(()));
        assert!(sh("exit 3", 2000).unwrap_err().starts_with("launch_failed"));
        // A failure that comes late: never reported as a success.
        assert!(sh("sleep 0.2; exit 1", 2000).unwrap_err().starts_with("launch_failed"));
        assert!(
            sh("sleep 0.5; exit 1", 50)
                .unwrap_err()
                .starts_with("launch_unconfirmed")
        );
        assert!(run_helper("no-such-helper-xyz", &[], Duration::from_millis(50)).is_err());
    }

    #[test]
    fn private_mode_never_resolves_to_a_folder() {
        let music = app(
            "org.example.Music",
            "[Desktop Entry]\nType=Application\nName=Music\nExec=music\n",
        );
        let f = vec![("music".to_string(), PathBuf::from("/home/s/Music"))];
        let apps = [music.clone()];
        assert_eq!(
            resolve_scoped("Music", &apps, &f, OpenScope::Normal).unwrap(),
            Target::Folder(PathBuf::from("/home/s/Music"))
        );
        assert_eq!(
            resolve_scoped("Music", &apps, &f, OpenScope::Private).unwrap(),
            Target::App(music)
        );
        // Only a folder by that name: Private mode refuses rather than opening it.
        assert!(
            resolve_scoped("Music", &[], &f, OpenScope::Private)
                .unwrap_err()
                .starts_with("unknown_app")
        );
    }

    #[test]
    fn the_index_reloads_only_when_a_directory_changes() {
        let root = std::env::temp_dir().join(format!("cachivache-index-{}", std::process::id()));
        let dir = root.join("applications");
        std::fs::create_dir_all(&dir).unwrap();
        let entry = |name: &str| format!("[Desktop Entry]\nType=Application\nName={name}\nExec={name}\n");
        std::fs::write(dir.join("a.desktop"), entry("Alpha")).unwrap();
        let dirs = vec![dir.clone()];
        let mut index = AppIndex::default();
        assert_eq!(index.apps(&dirs).len(), 1);
        // Cached: same result without reading files again.
        let first = index.apps(&dirs).as_ptr();
        assert_eq!(index.apps(&dirs).as_ptr(), first);
        // A new entry (written then renamed in, like a package manager) is seen.
        std::thread::sleep(std::time::Duration::from_millis(20));
        std::fs::write(root.join("b.tmp"), entry("Beta")).unwrap();
        std::fs::rename(root.join("b.tmp"), dir.join("b.desktop")).unwrap();
        let names: Vec<String> = index.apps(&dirs).iter().map(|a| a.name.clone()).collect();
        std::fs::remove_dir_all(&root).unwrap();
        assert_eq!(names, vec!["Alpha", "Beta"]);
    }

    #[test]
    fn an_entry_edited_in_place_is_never_launched_under_its_old_name() {
        let root = std::env::temp_dir().join(format!("cachivache-inplace-{}", std::process::id()));
        let dir = root.join("applications");
        std::fs::create_dir_all(&dir).unwrap();
        let file = dir.join("org.example.Tool.desktop");
        // Same length before and after, written in place right away: the
        // stamps may not change, the re-read before launch must catch it.
        let entry = |name: &str, exec: &str| format!("[Desktop Entry]\nType=Application\nName={name}\nExec={exec}\n");
        std::fs::write(&file, entry("Music", "player")).unwrap();
        let dirs = vec![dir.clone()];
        let mut index = AppIndex::default();
        assert!(matches!(
            index.resolve(&dirs, "music", &[], OpenScope::Private),
            Ok(Target::App(_))
        ));
        {
            use std::io::{Seek, Write};
            let mut f = std::fs::OpenOptions::new().write(true).open(&file).unwrap();
            f.rewind().unwrap();
            f.write_all(entry("Edits", "editor").as_bytes()).unwrap();
        }
        let after = index.resolve(&dirs, "music", &[], OpenScope::Private);
        let renamed = index.resolve(&dirs, "edits", &[], OpenScope::Private);
        std::fs::remove_dir_all(&root).unwrap();
        assert!(matches!(after, Err(e) if e.starts_with("unknown_app")));
        assert!(matches!(renamed, Ok(Target::App(a)) if a.name == "Edits"));
    }
}
