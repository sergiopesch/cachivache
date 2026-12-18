//! Hands-free listening: an energy voice-activity detector that cuts the
//! microphone stream into utterances. The same design (and defaults) as the
//! brain's `audio/vad.py` EnergyVAD: adaptive noise floor, a short run of
//! loud frames opens an utterance, a hangover of quiet closes it, with a
//! little audio from before the start kept so the first word is not clipped.
//!
//! PCM16 mono at [`voice::RATE`]; pure, so it is tested with synthetic audio.

use freefall_client_core::voice;

/// One frame: 20 ms.
pub const FRAME_SAMPLES: usize = voice::RATE as usize / 50;
pub const FRAME_BYTES: usize = FRAME_SAMPLES * 2;

#[derive(Debug, Clone)]
pub struct Params {
    /// Above the noise floor by this much is voiced.
    pub margin_db: f32,
    /// ... and never quieter than this.
    pub min_db: f32,
    /// Voiced audio in a row that opens an utterance.
    pub start_ms: u32,
    /// Quiet audio in a row that closes it. Every millisecond here is
    /// added to each request (the brain's VAD uses 700 ms; a pause inside a
    /// sentence is rarely longer than 400 ms).
    pub hangover_ms: u32,
    /// Kept from before the start.
    pub preroll_ms: u32,
    /// Quiet audio in a row after which the utterance so far is offered as
    /// a [`Heard::Peek`], so the brain can start transcribing it while the
    /// hangover runs. 0, or not shorter than the hangover: no peeks.
    pub peek_ms: u32,
    /// Utterances with less voiced audio than this are dropped (a cough, a click).
    pub min_voiced_ms: u32,
    /// Longest utterance; a longer one is cut here and sent.
    pub max_ms: u32,
}

impl Default for Params {
    fn default() -> Self {
        Params {
            margin_db: 12.0,
            min_db: -45.0,
            start_ms: 100,
            hangover_ms: 450,
            preroll_ms: 300,
            peek_ms: 150,
            min_voiced_ms: 300,
            max_ms: 20_000,
        }
    }
}

pub fn rms_dbfs(frame: &[i16]) -> f32 {
    if frame.is_empty() {
        return -120.0;
    }
    // Around the frame's mean: a microphone with a DC offset (the ThinkPad's
    // digital mic reads a steady ~9,900) must not look loud when quiet.
    let mean = frame.iter().map(|&s| f64::from(s)).sum::<f64>() / frame.len() as f64;
    let acc: f64 = frame.iter().map(|&s| (f64::from(s) - mean).powi(2)).sum::<f64>() / frame.len() as f64;
    if acc <= 0.0 {
        return -120.0;
    }
    (20.0 * (acc.sqrt() / 32768.0).log10()) as f32
}

/// What the detector reports.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Heard {
    /// The utterance so far, after [`Params::peek_ms`] of quiet: it may still go on.
    Peek(Vec<u8>),
    /// A finished utterance, and the byte length of its last peek when no
    /// voiced audio came after that peek (the peek's bytes are its start).
    Utterance(Vec<u8>, Option<usize>),
}

pub struct Vad {
    p: Params,
    /// Byte length of the last peek of the open utterance, while only quiet followed it.
    peeked: Option<usize>,
    noise_db: f32,
    active: bool,
    run_voiced: u32,
    run_quiet: u32,
    voiced_total: u32,
    pre: std::collections::VecDeque<Vec<i16>>,
    buf: Vec<i16>,
    partial: Vec<i16>,
    /// Frames seen so far, for the start-up calibration.
    seen: u32,
    odd: Vec<u8>,
}

/// The first 300 ms only learn the room's level: a fan or a hum already
/// running when listening starts never opens an utterance.
const CALIBRATE_FRAMES: u32 = 15;

/// The noise floor never rises above this: speech that starts as soon as
/// listening does (or a long stretch of talk) must not be learned as the
/// room, or later speech at the same level would never count.
const MAX_FLOOR_DB: f32 = -40.0;

fn frames(ms: u32) -> u32 {
    ms.div_ceil(20)
}

impl Vad {
    pub fn new(p: Params) -> Vad {
        Vad {
            p,
            peeked: None,
            noise_db: -60.0,
            active: false,
            run_voiced: 0,
            run_quiet: 0,
            voiced_total: 0,
            pre: Default::default(),
            buf: Vec::new(),
            partial: Vec::new(),
            seen: 0,
            odd: Vec::new(),
        }
    }

    pub fn active(&self) -> bool {
        self.active
    }

    /// Feed any amount of PCM16 (little-endian bytes); returns each finished
    /// utterance as PCM16 bytes, ready for the brain.
    pub fn feed(&mut self, pcm: &[u8]) -> Vec<Vec<u8>> {
        self.feed_heard(pcm)
            .into_iter()
            .filter_map(|h| match h {
                Heard::Utterance(u, _) => Some(u),
                Heard::Peek(_) => None,
            })
            .collect()
    }

    /// [`Self::feed`] with the peeks as well, in order.
    pub fn feed_heard(&mut self, pcm: &[u8]) -> Vec<Heard> {
        let mut out = Vec::new();
        // A read can end mid-sample: keep the odd byte for the next one.
        let mut bytes = std::mem::take(&mut self.odd);
        bytes.extend_from_slice(pcm);
        let whole = bytes.len() / 2 * 2;
        self.partial
            .extend(bytes[..whole].chunks_exact(2).map(|b| i16::from_le_bytes([b[0], b[1]])));
        self.odd = bytes[whole..].to_vec();
        let mut start = 0;
        while self.partial.len() - start >= FRAME_SAMPLES {
            let frame = self.partial[start..start + FRAME_SAMPLES].to_vec();
            start += FRAME_SAMPLES;
            if let Some(u) = self.frame(frame) {
                out.push(u);
            }
        }
        self.partial.drain(..start);
        out
    }

    fn frame(&mut self, frame: Vec<i16>) -> Option<Heard> {
        let db = rms_dbfs(&frame);
        if self.seen < CALIBRATE_FRAMES {
            self.seen += 1;
            // The quietest of the first frames is the floor to start from:
            // speech already under way has pauses between syllables.
            self.noise_db = if self.seen == 1 { db } else { self.noise_db.min(db) }.min(MAX_FLOOR_DB);
            self.pre.push_back(frame);
            return None;
        }
        let voiced = db > self.p.min_db.max(self.noise_db + self.p.margin_db);
        if !self.active {
            if !voiced {
                self.noise_db = (0.95 * self.noise_db + 0.05 * db).min(MAX_FLOOR_DB);
            }
            self.pre.push_back(frame);
            while self.pre.len() as u32 > frames(self.p.preroll_ms).max(frames(self.p.start_ms)) {
                self.pre.pop_front();
            }
            self.run_voiced = if voiced { self.run_voiced + 1 } else { 0 };
            if self.run_voiced >= frames(self.p.start_ms) {
                self.active = true;
                self.run_quiet = 0;
                self.voiced_total = self.run_voiced;
                self.buf = self.pre.drain(..).flatten().collect();
            }
            return None;
        }
        self.buf.extend_from_slice(&frame);
        if voiced {
            self.run_quiet = 0;
            self.voiced_total += 1;
            self.peeked = None; // it went on: an earlier peek is only a part
        } else {
            self.run_quiet += 1;
        }
        let too_long = self.buf.len() >= self.p.max_ms as usize * voice::RATE as usize / 1000;
        if self.run_quiet >= frames(self.p.hangover_ms) || too_long {
            return self.close();
        }
        let peek = frames(self.p.peek_ms);
        if peek > 0
            && peek < frames(self.p.hangover_ms)
            && self.run_quiet == peek
            && self.voiced_total >= frames(self.p.min_voiced_ms)
        {
            let bytes = voice::to_bytes(&self.buf);
            self.peeked = Some(bytes.len());
            return Some(Heard::Peek(bytes));
        }
        None
    }

    /// End now (listening was turned off): the utterance so far, if it is one.
    pub fn flush(&mut self) -> Option<Vec<u8>> {
        match self.close() {
            Some(Heard::Utterance(u, _)) if !u.is_empty() => Some(u),
            _ => None,
        }
    }

    /// Close the open utterance now, without waiting out the hangover: the
    /// brain read the peek of `peeked` bytes as one complete instant command.
    /// Only while that peek is still the last thing heard: once speech went
    /// on after it, or another utterance is open, nothing is closed.
    pub fn finish(&mut self, peeked: usize) -> Option<Heard> {
        if self.active && self.peeked == Some(peeked) {
            self.close()
        } else {
            None
        }
    }

    fn close(&mut self) -> Option<Heard> {
        if !self.active {
            return None;
        }
        self.active = false;
        self.run_voiced = 0;
        let buf = std::mem::take(&mut self.buf);
        let voiced = std::mem::take(&mut self.voiced_total);
        let peeked = self.peeked.take();
        if voiced < frames(self.p.min_voiced_ms) {
            return None;
        }
        Some(Heard::Utterance(voice::to_bytes(&buf), peeked))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tone(ms: u32, amp: f32) -> Vec<u8> {
        let n = voice::RATE as usize * ms as usize / 1000;
        let s: Vec<i16> = (0..n)
            .map(|i| (amp * (i as f32 * 2.0 * std::f32::consts::PI * 220.0 / voice::RATE as f32).sin()) as i16)
            .collect();
        voice::to_bytes(&s)
    }

    fn hiss(ms: u32) -> Vec<u8> {
        // Quiet background, about -66 dBFS.
        let n = voice::RATE as usize * ms as usize / 1000;
        let s: Vec<i16> = (0..n).map(|i| if i % 2 == 0 { 16 } else { -16 }).collect();
        voice::to_bytes(&s)
    }

    #[test]
    fn speech_between_pauses_is_one_utterance_with_its_start_kept() {
        let mut v = Vad::new(Params::default());
        assert!(v.feed(&hiss(1000)).is_empty());
        assert!(v.feed(&tone(1500, 8000.0)).is_empty());
        assert!(v.active());
        // A pause shorter than the hangover does not end it.
        assert!(v.feed(&hiss(400)).is_empty());
        assert!(v.feed(&tone(500, 8000.0)).is_empty());
        let out = v.feed(&hiss(1000));
        assert_eq!(out.len(), 1);
        let secs = out[0].len() as f32 / 2.0 / voice::RATE as f32;
        // 1.5 + 0.4 + 0.5 s of it, the hangover, and up to 0.3 s before it.
        assert!((2.4..3.6).contains(&secs), "{secs}");
        assert!(!v.active());
    }

    #[test]
    fn a_peek_during_the_hangover_is_the_start_of_the_utterance() {
        let mut v = Vad::new(Params::default());
        assert!(v.feed_heard(&hiss(1000)).is_empty());
        assert!(v.feed_heard(&tone(1200, 8000.0)).is_empty());
        let out = v.feed_heard(&hiss(1000));
        let [Heard::Peek(peek), Heard::Utterance(whole, Some(n))] = &out[..] else {
            panic!("{out:?}");
        };
        assert_eq!(*n, peek.len());
        assert_eq!(&whole[..*n], &peek[..]);
        // The rest is only the hangover's quiet.
        let rest = (whole.len() - n) as f32 / 2.0 / voice::RATE as f32;
        assert!((0.25..0.35).contains(&rest), "{rest}");
    }

    #[test]
    fn a_complete_command_closes_at_once_unless_speech_went_on() {
        let mut v = Vad::new(Params::default());
        v.feed_heard(&hiss(400));
        let mut out = v.feed_heard(&tone(600, 8000.0));
        out.extend(v.feed_heard(&hiss(200)));
        let [Heard::Peek(peek)] = &out[..] else {
            panic!("expected one peek, got {out:?}");
        };
        // Another length is another peek: nothing closes.
        assert_eq!(v.finish(peek.len() + 2), None);
        // 200 ms into the 450 ms pause: closed now, with its peek's length.
        let Some(Heard::Utterance(whole, Some(n))) = v.finish(peek.len()) else {
            panic!("expected the utterance");
        };
        assert_eq!(n, peek.len());
        assert_eq!(&whole[..n], &peek[..]);
        assert!(!v.active());
        // Closed: the rest of the pause gives nothing more, and a second answer nothing.
        assert!(v.feed_heard(&hiss(600)).is_empty());
        assert_eq!(v.finish(peek.len()), None);

        // He went on after the pause: the answer about the first part closes nothing.
        let mut out = v.feed_heard(&tone(600, 8000.0));
        out.extend(v.feed_heard(&hiss(200)));
        let [Heard::Peek(first)] = &out[..] else {
            panic!("expected one peek, got {out:?}");
        };
        assert!(v.feed_heard(&tone(200, 8000.0)).is_empty());
        assert_eq!(v.finish(first.len()), None);
        assert!(v.active());
    }

    #[test]
    fn speech_after_a_peek_makes_it_only_a_part() {
        let mut v = Vad::new(Params::default());
        v.feed_heard(&hiss(1000));
        v.feed_heard(&tone(1200, 8000.0));
        // A 0.3 s pause: peeked, then the speaker goes on.
        let out = v.feed_heard(&hiss(300));
        assert!(matches!(&out[..], [Heard::Peek(_)]), "{out:?}");
        assert!(v.feed_heard(&tone(600, 8000.0)).is_empty());
        let out = v.feed_heard(&hiss(1000));
        let [Heard::Peek(second), Heard::Utterance(whole, Some(n))] = &out[..] else {
            panic!("{out:?}");
        };
        // Only the last peek counts, and it covers both parts.
        assert_eq!((*n, &whole[..*n]), (second.len(), &second[..]));
        // No peeks: never a peeked length.
        let mut v = Vad::new(Params {
            peek_ms: 0,
            ..Params::default()
        });
        v.feed_heard(&hiss(1000));
        v.feed_heard(&tone(1200, 8000.0));
        assert!(matches!(&v.feed_heard(&hiss(1000))[..], [Heard::Utterance(_, None)]));
    }

    #[test]
    fn a_click_is_never_peeked() {
        let mut v = Vad::new(Params::default());
        v.feed_heard(&hiss(1000));
        let mut audio = tone(120, 8000.0);
        audio.extend(hiss(1000));
        assert!(v.feed_heard(&audio).is_empty());
    }

    #[test]
    fn two_requests_with_a_long_pause_are_two_utterances() {
        let mut v = Vad::new(Params::default());
        let mut audio = hiss(500);
        audio.extend(tone(800, 6000.0));
        audio.extend(hiss(1200));
        audio.extend(tone(600, 6000.0));
        audio.extend(hiss(1200));
        assert_eq!(v.feed(&audio).len(), 2);
    }

    #[test]
    fn clicks_and_silence_are_never_sent() {
        let mut v = Vad::new(Params::default());
        assert!(v.feed(&hiss(3000)).is_empty());
        let mut click = tone(120, 20000.0);
        click.extend(hiss(1000));
        assert!(v.feed(&click).is_empty(), "too little voiced audio");
        assert!(v.flush().is_none());
    }

    #[test]
    fn odd_sized_reads_and_a_cut_at_the_cap() {
        let p = Params {
            max_ms: 1000,
            ..Params::default()
        };
        let mut v = Vad::new(p);
        let mut audio = hiss(500);
        audio.extend(tone(2600, 8000.0));
        let mut got = Vec::new();
        for chunk in audio.chunks(333) {
            got.extend(v.feed(chunk));
        }
        assert_eq!(got.len(), 2, "cut at the cap, then a new one starts");
        assert!(v.active());
        assert!(v.flush().is_some());
    }

    #[test]
    fn a_noisy_room_is_learned_and_speech_above_it_still_counts() {
        let mut v = Vad::new(Params::default());
        // Steady fan noise at about -40 dBFS, louder than min_db, running
        // when listening starts: it never opens an utterance.
        assert!(v.feed(&tone(5000, 330.0)).is_empty());
        assert!(!v.active());
        // Speech well above it does, and the fan alone closes it again.
        assert!(v.feed(&tone(800, 10000.0)).is_empty());
        assert_eq!(v.feed(&tone(1500, 330.0)).len(), 1);
    }

    #[test]
    fn speech_that_starts_with_listening_is_not_learned_as_the_room() {
        let mut v = Vad::new(Params::default());
        // No quiet first: the request is already being said.
        let mut audio = tone(1500, 6000.0);
        audio.extend(hiss(1000));
        audio.extend(tone(800, 6000.0)); // and the next one, at the same level
        audio.extend(hiss(1000));
        assert_eq!(v.feed(&audio).len(), 2);
    }

    #[test]
    fn a_microphone_dc_offset_is_not_loudness() {
        let offset = |pcm: Vec<u8>| -> Vec<u8> {
            let s: Vec<i16> = pcm
                .chunks_exact(2)
                .map(|b| i16::from_le_bytes([b[0], b[1]]).saturating_add(9900))
                .collect();
            voice::to_bytes(&s)
        };
        let mut v = Vad::new(Params::default());
        assert!(v.feed(&offset(hiss(1000))).is_empty());
        assert!(!v.active());
        assert!(v.feed(&offset(tone(800, 6000.0))).is_empty());
        assert_eq!(v.feed(&offset(hiss(1000))).len(), 1);
    }
}
