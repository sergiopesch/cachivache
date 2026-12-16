//! `bluetooth connect|disconnect "Device"` lines: which already paired
//! device a spoken name means. Plain std (the D-Bus side is in
//! `bluetooth_dbus`), so it builds everywhere and is tested without BlueZ.
//!
//! Only paired devices are ever candidates: this never pairs, so a new
//! device still needs Sergio in the system settings (AGENTS.md).

/// A BlueZ device (`org.bluez.Device1`), as much as matching needs.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct Device {
    pub path: String,
    pub alias: String,
    pub name: String,
    /// freedesktop icon name BlueZ derives from the device class.
    pub icon: String,
    pub paired: bool,
    pub connected: bool,
}

/// Spoken kinds of device and the BlueZ icons that mean them.
const KINDS: &[(&[&str], &[&str])] = &[
    (
        &[
            "headphones",
            "headphone",
            "earphones",
            "earbuds",
            "buds",
            "headset",
            "airpods",
        ],
        &["audio-headphones", "audio-headset"],
    ),
    (&["speaker", "speakers"], &["audio-speakers", "audio-card"]),
    (&["keyboard"], &["input-keyboard"]),
    (&["mouse", "trackpad"], &["input-mouse", "input-tablet"]),
    (&["controller", "gamepad"], &["input-gaming"]),
    (&["phone"], &["phone"]),
];

fn norm(s: &str) -> String {
    let s = s.trim().to_lowercase();
    let s = s.strip_prefix("my ").or_else(|| s.strip_prefix("the ")).unwrap_or(&s);
    s.trim().to_string()
}

/// The one paired device `asked` names: by its alias or name, else by kind
/// ("headphones"), else by a whole word of its alias ("sony"). More than one
/// match is an error naming them, so the user can say which.
pub fn pick<'a>(devices: &'a [Device], asked: &str) -> Result<&'a Device, String> {
    let asked = norm(asked);
    let paired: Vec<&Device> = devices.iter().filter(|d| d.paired).collect();
    if paired.is_empty() {
        return Err("unknown_device: no paired Bluetooth devices (pair one in Settings first)".into());
    }
    let one = |found: Vec<&'a Device>| -> Option<Result<&'a Device, String>> {
        match found.len() {
            0 => None,
            1 => Some(Ok(found[0])),
            _ => Some(Err(format!(
                "ambiguous_device: {asked:?} matches {}; say which",
                names(&found)
            ))),
        }
    };
    let exact = |query: &str| {
        one(paired
            .iter()
            .copied()
            .filter(|d| norm(&d.alias) == query || norm(&d.name) == query)
            .collect())
    };
    if let Some(r) = exact(&asked) {
        return r;
    }
    // Mirror the parser’s smart quotes only as a fallback, when
    // BlueZ has no device by the literal name, even among unpaired devices.
    if asked.contains(['‘', '’', '“', '”', '„'])
        && !devices
            .iter()
            .any(|d| !d.paired && (norm(&d.alias) == asked || norm(&d.name) == asked))
        && let Some(r) = exact(&asked.replace(['‘', '’'], "'").replace(['“', '”', '„'], "\""))
    {
        return r;
    }
    let by_kind = |word: &str| {
        let (_, icons) = KINDS.iter().find(|(words, _)| words.contains(&word))?;
        let kind = paired
            .iter()
            .copied()
            .filter(|d| icons.contains(&d.icon.as_str()))
            .collect();
        one(kind)
    };
    if let Some(r) = by_kind(&asked) {
        return r;
    }
    let words: Vec<&str> = asked.split_whitespace().collect();
    let partial = paired
        .iter()
        .copied()
        .filter(|d| {
            let alias = d.alias.to_lowercase();
            let have: Vec<&str> = alias
                .split(|c: char| !c.is_alphanumeric() && c != '-')
                .filter(|w| !w.is_empty())
                .collect();
            !words.is_empty() && words.iter().all(|w| have.contains(w))
        })
        .collect();
    if let Some(r) = one(partial) {
        return r;
    }
    // Spanish kind words were already valid alias queries. Only use the
    // icon fallback if no paired name matched, even as a whole word.
    let spanish_kind = match asked.as_str() {
        "auriculares" => Some("headphones"),
        "altavoz" => Some("speaker"),
        _ => None,
    };
    if let Some(kind) = spanish_kind {
        // Never substitute a different speaker or headset when BlueZ knows
        // the requested device by that exact name but it is not paired.
        if devices
            .iter()
            .any(|d| !d.paired && (norm(&d.alias) == asked || norm(&d.name) == asked))
        {
            return Err(format!("unknown_device: {asked:?} is not paired"));
        }
        if let Some(r) = by_kind(kind) {
            return r;
        }
    }
    Err(format!(
        "unknown_device: no paired device called {asked:?} (paired: {})",
        names(&paired)
    ))
}

/// The one paired device whose alias is exactly `alias` (a card's Undo, which
/// names the device the client changed). No kind, word, case or quote
/// fallback: a similar device left after the original went away is never
/// picked.
pub fn pick_exact<'a>(devices: &'a [Device], alias: &str) -> Result<&'a Device, String> {
    let found: Vec<&Device> = devices.iter().filter(|d| d.paired && d.alias == alias).collect();
    match found.as_slice() {
        [d] => Ok(d),
        [] => Err(format!("unknown_device: no paired device is named exactly {alias:?}")),
        many => Err(format!(
            "ambiguous_device: {} paired devices are named {alias:?}",
            many.len()
        )),
    }
}

/// Up to five aliases, for an error the user can answer.
fn names(devices: &[&Device]) -> String {
    let mut out: Vec<String> = devices.iter().take(5).map(|d| format!("{:?}", d.alias)).collect();
    if devices.len() > 5 {
        out.push(format!("and {} more", devices.len() - 5));
    }
    out.join(", ")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn dev(alias: &str, icon: &str, paired: bool) -> Device {
        Device {
            path: format!("/org/bluez/hci0/dev_{}", alias.replace(' ', "_")),
            alias: alias.into(),
            name: alias.into(),
            icon: icon.into(),
            paired,
            connected: false,
        }
    }

    #[test]
    fn an_exact_pick_never_falls_back_to_a_similar_device() {
        let devices = vec![
            dev("Studio Pro", "audio-headphones", true),
            dev("Studio", "audio-headphones", false),
        ];
        // "Studio" went away (unpaired): the fuzzy pick finds Studio Pro...
        assert_eq!(pick(&devices, "Studio").unwrap().alias, "Studio Pro");
        // ...the exact one refuses.
        assert!(
            pick_exact(&devices, "Studio")
                .unwrap_err()
                .starts_with("unknown_device")
        );
        assert!(pick_exact(&devices, "studio pro").is_err(), "case counts");
        assert_eq!(pick_exact(&devices, "Studio Pro").unwrap().alias, "Studio Pro");
        let twins = vec![
            dev("Buds", "audio-headphones", true),
            dev("Buds", "audio-headphones", true),
        ];
        assert!(pick_exact(&twins, "Buds").unwrap_err().starts_with("ambiguous_device"));
    }

    #[test]
    fn picks_a_paired_device_by_name_kind_or_word() {
        let devices = [
            dev("Sony WH-1000XM5", "audio-headphones", true),
            dev("MX Keys", "input-keyboard", true),
            dev("Kitchen Speaker", "audio-speakers", true),
            dev("Stranger's Buds", "audio-headphones", false),
        ];
        let alias = |asked: &str| pick(&devices, asked).map(|d| d.alias.as_str());
        assert_eq!(alias("Sony WH-1000XM5"), Ok("Sony WH-1000XM5"));
        assert_eq!(alias("my sony wh-1000xm5"), Ok("Sony WH-1000XM5"));
        assert_eq!(
            alias("headphones"),
            Ok("Sony WH-1000XM5"),
            "the unpaired buds never count"
        );
        assert_eq!(alias("the keyboard"), Ok("MX Keys"));
        assert_eq!(alias("speaker"), Ok("Kitchen Speaker"));
        assert_eq!(alias("sony"), Ok("Sony WH-1000XM5"));
        assert_eq!(alias("kitchen"), Ok("Kitchen Speaker"));
        let err = alias("stranger's buds").unwrap_err();
        assert!(err.starts_with("unknown_device"), "{err}");
        assert!(alias("so").is_err(), "a whole word, not a prefix");
    }

    #[test]
    fn literal_apostrophes_win_before_transcript_fallback() {
        let mut devices = vec![dev("Jo's Buds", "", true), dev("'80s Speaker", "", true)];
        assert_eq!(pick(&devices, "‘80s Speaker").unwrap().alias, "'80s Speaker");
        assert_eq!(pick(&devices, "Jo’s Buds").unwrap().alias, "Jo's Buds");
        devices.push(dev("Jo's Buds", "", true));
        assert!(pick(&devices, "Jo’s Buds").unwrap_err().starts_with("ambiguous_device"));
        devices.pop();
        devices.push(dev("Jo’s Buds", "", false));
        assert!(pick(&devices, "Jo’s Buds").unwrap_err().starts_with("unknown_device"));
        devices[2].paired = true;
        assert_eq!(pick(&devices, "Jo’s Buds").unwrap().alias, "Jo’s Buds");
        assert_eq!(pick(&devices, "Jo's Buds").unwrap().alias, "Jo's Buds");
    }

    #[test]
    fn smart_quotes_fall_back_together_after_a_literal_miss() {
        let straight = r#"Jo's "Buds""#;
        let curly = "Jo’s “Buds”";
        let mut devices = vec![dev(straight, "", true)];
        assert_eq!(pick(&devices, curly).unwrap().alias, straight);
        assert_eq!(pick(&devices, "Jo‘s „Buds”").unwrap().alias, straight);
        devices.push(dev(curly, "", false));
        assert!(pick(&devices, curly).unwrap_err().starts_with("unknown_device"));
        devices[1].paired = true;
        assert_eq!(pick(&devices, curly).unwrap().alias, curly);
    }

    #[test]
    fn spanish_audio_kinds_require_one_paired_match_and_prefer_an_exact_name() {
        let mut devices = vec![
            dev("Sony", "audio-headset", true),
            dev("Kitchen", "audio-speakers", true),
            dev("Other", "audio-headphones", false),
        ];
        assert_eq!(pick(&devices, "auriculares").unwrap().alias, "Sony");
        assert_eq!(pick(&devices, "altavoz").unwrap().alias, "Kitchen");
        devices.push(dev("Buds", "audio-headphones", true));
        assert!(
            pick(&devices, "auriculares")
                .unwrap_err()
                .starts_with("ambiguous_device")
        );
        devices.push(dev("Auriculares", "audio-headphones", true));
        assert_eq!(pick(&devices, "auriculares").unwrap().alias, "Auriculares");
    }

    #[test]
    fn spanish_kinds_never_override_words_in_paired_aliases() {
        let mut devices = vec![
            dev("Altavoz del salón", "", true),
            dev("Kitchen", "audio-speakers", true),
            dev("Mis auriculares azules", "", true),
            dev("Buds", "audio-headphones", true),
        ];
        assert_eq!(pick(&devices, "my altavoz").unwrap().alias, "Altavoz del salón");
        assert_eq!(pick(&devices, "auriculares").unwrap().alias, "Mis auriculares azules");
        devices.push(dev("Altavoz de viaje", "", true));
        assert!(pick(&devices, "altavoz").unwrap_err().starts_with("ambiguous_device"));
    }

    #[test]
    fn an_unpaired_spanish_name_does_not_select_another_paired_device() {
        let devices = [
            dev("Altavoz", "", false),
            dev("Kitchen", "audio-speakers", true),
            Device {
                name: "Auriculares".into(),
                ..dev("Old buds", "", false)
            },
            dev("Sony", "audio-headphones", true),
        ];
        for asked in ["my altavoz", "auriculares"] {
            assert!(pick(&devices, asked).unwrap_err().starts_with("unknown_device"));
        }
    }

    #[test]
    fn two_matches_are_an_error_that_names_them() {
        let devices = [
            dev("Sony WH-1000XM5", "audio-headphones", true),
            dev("Pixel Buds", "audio-headphones", true),
        ];
        let err = pick(&devices, "headphones").unwrap_err();
        assert!(
            err.starts_with("ambiguous_device") && err.contains("Pixel Buds") && err.contains("Sony"),
            "{err}"
        );
        assert_eq!(pick(&devices, "pixel buds").unwrap().alias, "Pixel Buds");
        assert!(pick(&[], "headphones").unwrap_err().contains("no paired"));
    }
}
