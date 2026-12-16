//! Speech input as the brain takes it: PCM16 little endian, mono, 24 kHz,
//! sent as `audio_in` media frames and closed with `input.audio.end`.
//!
//! Audio is only held in memory for the request: nothing is written to disk.

/// The brain's input rate.
pub const RATE: u32 = 24_000;
/// 100 ms of audio per media frame.
pub const CHUNK_BYTES: usize = (RATE as usize / 10) * 2;
/// The longest push to talk the brain transcribes (its `MAX_TALK_S`).
pub const MAX_SECONDS: u32 = 120;

/// A WAV's format and the size of its audio.
struct Header {
    channels: u16,
    rate: u32,
    data_len: usize,
}

/// Read the chunk headers of a WAV of `file_len` bytes, seeking past
/// chunks other than `fmt `, and stop at the start of the `data` chunk.
/// Only `fmt ` (at most 64 bytes used) is read into memory. Refused: a
/// cut-short or partial-sample file, empty audio, and audio over
/// [`MAX_SECONDS`], before any of it is read.
fn header<R: std::io::Read + std::io::Seek>(r: &mut R, file_len: u64) -> Result<Header, String> {
    use std::io::SeekFrom;
    let io = |e: std::io::Error| e.to_string();
    let mut riff = [0u8; 12];
    if file_len < 12 {
        return Err("not a WAV file".into());
    }
    r.read_exact(&mut riff).map_err(io)?;
    if &riff[0..4] != b"RIFF" || &riff[8..12] != b"WAVE" {
        return Err("not a WAV file".into());
    }
    // Chunks live inside the RIFF container: bytes after it are not audio.
    let riff_end = 8 + u64::from(u32::from_le_bytes(riff[4..8].try_into().unwrap()));
    if riff_end > file_len {
        return Err("WAV is cut short".into());
    }
    let file_len = riff_end;
    let mut format: Option<(u16, u32)> = None;
    let mut at: u64 = 12;
    let mut chunks = 0;
    while at + 8 <= file_len {
        // Real files have a handful of chunks before the audio.
        chunks += 1;
        if chunks > MAX_CHUNKS {
            return Err("WAV has too many chunks before its audio".into());
        }
        let mut head = [0u8; 8];
        r.read_exact(&mut head).map_err(io)?;
        let size = u64::from(u32::from_le_bytes(head[4..8].try_into().unwrap()));
        let body_at = at + 8;
        if body_at + size > file_len {
            return Err("WAV is cut short".into());
        }
        match &head[0..4] {
            b"data" => {
                let (channels, rate) = format.ok_or("WAV data comes before its format")?;
                let frame = 2 * u64::from(channels);
                if size == 0 {
                    return Err("WAV has no audio data".into());
                }
                if size % frame != 0 {
                    return Err("WAV ends partway through a sample".into());
                }
                if size / frame > u64::from(rate) * u64::from(MAX_SECONDS) {
                    return Err(format!("WAV is longer than {MAX_SECONDS} s"));
                }
                return Ok(Header {
                    channels,
                    rate,
                    data_len: size as usize,
                });
            }
            b"fmt " => {
                let mut body = vec![0u8; size.min(64) as usize];
                r.read_exact(&mut body).map_err(io)?;
                format = Some(wav_format(&body)?);
            }
            _ => {}
        }
        // Chunks are padded to an even size.
        at = body_at + size + (size & 1);
        r.seek(SeekFrom::Start(at)).map_err(io)?;
    }
    Err("WAV has no audio data".into())
}

/// Read `h`'s audio from `r` (at the start of the data) and convert it.
fn audio<R: std::io::Read>(r: &mut R, h: &Header) -> Result<Vec<u8>, String> {
    // Downmixed a block at a time: only the mono samples are held, never
    // the whole multichannel input.
    let frame = 2 * usize::from(h.channels);
    let mut mono = Vec::with_capacity(h.data_len / frame);
    let mut block = vec![0; frame * 4096];
    let mut left = h.data_len;
    while left > 0 {
        let n = left.min(block.len());
        r.read_exact(&mut block[..n])
            .map_err(|_| "WAV is cut short".to_string())?;
        mono.extend(downmix(&block[..n], h.channels));
        left -= n;
    }
    Ok(to_bytes(&resample(&mono, h.rate, RATE)))
}

/// The speech in a WAV file's bytes (PCM16, any rate, up to 8 channels) as
/// PCM16 mono at 24 kHz: channels averaged, then resampled linearly.
/// Refused: anything that is not 16-bit PCM, cut short, or longer than
/// [`MAX_SECONDS`].
pub fn read_wav(bytes: &[u8]) -> Result<Vec<u8>, String> {
    let mut r = std::io::Cursor::new(bytes);
    let h = header(&mut r, bytes.len() as u64)?;
    audio(&mut r, &h)
}

/// [`read_wav`] for a file, reading only its chunk headers and then its
/// audio, which the header has already bounded: a huge or endless file is
/// refused, not loaded.
pub fn read_wav_file(path: &std::path::Path) -> Result<Vec<u8>, String> {
    // Checked before opening: opening a FIFO with no writer would block.
    if !std::fs::metadata(path).map_err(|e| e.to_string())?.is_file() {
        return Err("not a regular file".into());
    }
    let f = std::fs::File::open(path).map_err(|e| e.to_string())?;
    let meta = f.metadata().map_err(|e| e.to_string())?;
    if !meta.is_file() {
        return Err("not a regular file".into());
    }
    let mut r = std::io::BufReader::new(f);
    let h = header(&mut r, meta.len())?;
    audio(&mut r, &h)
}

/// (channels, rate) of a 16-bit PCM `fmt ` chunk.
fn wav_format(fmt: &[u8]) -> Result<(u16, u32), String> {
    if fmt.len() < 16 {
        return Err("WAV format chunk is too short".into());
    }
    let tag = u16::from_le_bytes([fmt[0], fmt[1]]);
    let channels = u16::from_le_bytes([fmt[2], fmt[3]]);
    let rate = u32::from_le_bytes(fmt[4..8].try_into().unwrap());
    let bits = u16::from_le_bytes([fmt[14], fmt[15]]);
    // 0xFFFE (extensible) names its real format in a sub-format GUID: only
    // the whole PCM GUID is PCM.
    let pcm = tag == 1 || (tag == 0xFFFE && fmt.len() >= 40 && fmt[24..40] == PCM_GUID);
    if !pcm || bits != 16 {
        return Err("WAV must be 16-bit PCM".into());
    }
    if !(1..=8).contains(&channels) || !(8_000..=192_000).contains(&rate) {
        return Err("WAV has no channels or an unusual rate".into());
    }
    Ok((channels, rate))
}

fn downmix(data: &[u8], channels: u16) -> Vec<i16> {
    let n = channels as usize;
    data.chunks_exact(2 * n)
        .map(|frame| {
            let sum: i32 = frame
                .chunks_exact(2)
                .map(|s| i32::from(i16::from_le_bytes([s[0], s[1]])))
                .sum();
            (sum / n as i32) as i16
        })
        .collect()
}

/// KSDATAFORMAT_SUBTYPE_PCM as stored in a WAV file.
const PCM_GUID: [u8; 16] = [1, 0, 0, 0, 0, 0, 0x10, 0, 0x80, 0, 0, 0xAA, 0, 0x38, 0x9B, 0x71];

/// Chunks read before giving up on finding the audio.
const MAX_CHUNKS: usize = 1024;

/// Taps of the anti-alias filter (odd, so it has a centre).
const TAPS: usize = 63;

/// The taps of a windowed-sinc low-pass (Hann) at `cutoff` (a fraction of
/// the input rate), so a downsampled signal has nothing above its new
/// Nyquist frequency to fold back into the speech band.
fn lowpass_taps(cutoff: f64) -> Vec<f64> {
    let half = (TAPS / 2) as isize;
    let mut taps: Vec<f64> = (0..TAPS as isize)
        .map(|i| {
            let n = (i - half) as f64;
            let sinc = if n == 0.0 {
                2.0 * cutoff
            } else {
                (2.0 * std::f64::consts::PI * cutoff * n).sin() / (std::f64::consts::PI * n)
            };
            let hann = 0.5 - 0.5 * (2.0 * std::f64::consts::PI * i as f64 / (TAPS - 1) as f64).cos();
            sinc * hann
        })
        .collect();
    let gain: f64 = taps.iter().sum();
    taps.iter_mut().for_each(|t| *t /= gain);
    taps
}

/// From `from` Hz to `to` Hz: low-passed first when going down (no
/// aliasing), then linearly interpolated. The filter runs only at the
/// input samples the interpolation reads, so no filtered copy of the whole
/// input is held.
pub fn resample(samples: &[i16], from: u32, to: u32) -> Vec<i16> {
    if from == to || samples.is_empty() {
        return samples.to_vec();
    }
    // Just under the new Nyquist frequency.
    let taps = (to < from).then(|| lowpass_taps(0.45 * f64::from(to) / f64::from(from)));
    let half = (TAPS / 2) as isize;
    let last = samples.len() as isize - 1;
    let at = |j: usize| -> f64 {
        match &taps {
            Some(taps) => taps
                .iter()
                .enumerate()
                .map(|(k, t)| t * f64::from(samples[(j as isize + k as isize - half).clamp(0, last) as usize]))
                .sum(),
            None => f64::from(samples[j]),
        }
    };
    let out_len = (samples.len() as u64 * u64::from(to) / u64::from(from)) as usize;
    let step = f64::from(from) / f64::from(to);
    (0..out_len)
        .map(|i| {
            let pos = i as f64 * step;
            let j = pos as usize;
            let frac = pos - j as f64;
            let a = at(j);
            // At a whole input position the next sample has no weight.
            let b = if frac == 0.0 || j + 1 >= samples.len() {
                a
            } else {
                at(j + 1)
            };
            (a + (b - a) * frac).round().clamp(-32768.0, 32767.0) as i16
        })
        .collect()
}

pub fn to_bytes(samples: &[i16]) -> Vec<u8> {
    samples.iter().flat_map(|s| s.to_le_bytes()).collect()
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    /// A 16-bit PCM WAV of `samples` (interleaved).
    pub fn wav(rate: u32, channels: u16, samples: &[i16]) -> Vec<u8> {
        let data = to_bytes(samples);
        let mut out = Vec::new();
        out.extend_from_slice(b"RIFF");
        out.extend_from_slice(&(36 + data.len() as u32).to_le_bytes());
        out.extend_from_slice(b"WAVEfmt ");
        out.extend_from_slice(&16u32.to_le_bytes());
        out.extend_from_slice(&1u16.to_le_bytes());
        out.extend_from_slice(&channels.to_le_bytes());
        out.extend_from_slice(&rate.to_le_bytes());
        out.extend_from_slice(&(rate * u32::from(channels) * 2).to_le_bytes());
        out.extend_from_slice(&(channels * 2).to_le_bytes());
        out.extend_from_slice(&16u16.to_le_bytes());
        out.extend_from_slice(b"data");
        out.extend_from_slice(&(data.len() as u32).to_le_bytes());
        out.extend_from_slice(&data);
        out
    }

    /// Set the RIFF size to the bytes after it, after editing a test file.
    fn fix_riff(bytes: &mut [u8]) {
        let n = bytes.len() as u32 - 8;
        bytes[4..8].copy_from_slice(&n.to_le_bytes());
    }

    #[test]
    fn extensible_wavs_need_the_whole_pcm_guid() {
        let fmt = |guid: [u8; 16]| {
            let mut f = vec![0xFE, 0xFF, 1, 0];
            f.extend(24_000u32.to_le_bytes());
            f.extend(48_000u32.to_le_bytes());
            f.extend([2, 0, 16, 0, 22, 0, 16, 0, 4, 0, 0, 0]);
            f.extend(guid);
            f
        };
        assert_eq!(wav_format(&fmt(PCM_GUID)).unwrap(), (1, 24_000));
        let mut other = PCM_GUID;
        other[15] ^= 1;
        assert!(wav_format(&fmt(other)).is_err());
        assert!(wav_format(&fmt(PCM_GUID)[..26]).is_err(), "a cut-short extension");
    }

    #[test]
    fn a_file_of_endless_tiny_chunks_is_refused_quickly() {
        let build = |junk: usize| {
            let mut bytes = wav(24_000, 1, &[]);
            bytes.truncate(36); // RIFF and fmt only
            for _ in 0..junk {
                bytes.extend(*b"JUNK\0\0\0\0");
            }
            bytes.extend(*b"data\x02\0\0\0\x07\0");
            fix_riff(&mut bytes);
            bytes
        };
        // Just under the cap still reads; past it is refused.
        assert_eq!(read_wav(&build(MAX_CHUNKS - 2)).unwrap().len(), 2);
        let err = read_wav(&build(MAX_CHUNKS)).unwrap_err();
        assert!(err.contains("too many chunks"), "{err}");
    }

    #[test]
    fn many_channels_at_a_high_rate_are_downmixed_in_blocks() {
        // 8 channels at 192 kHz for longer than one read block.
        let frames = 4096 * 3 + 5;
        let samples: Vec<i16> = (0..frames).flat_map(|_| [800i16; 8]).collect();
        let out = read_wav(&wav(192_000, 8, &samples)).unwrap();
        assert_eq!(out.len(), 2 * (frames * 24_000 / 192_000));
        let mid = i16::from_le_bytes([out[200], out[201]]);
        assert_eq!(mid, 800, "a constant stays constant through the filter");
    }

    #[test]
    fn a_24k_mono_wav_passes_through_unchanged() {
        let samples: Vec<i16> = (0..2400).map(|i| (i % 300) as i16 * 100).collect();
        assert_eq!(read_wav(&wav(24_000, 1, &samples)).unwrap(), to_bytes(&samples));
    }

    #[test]
    fn stereo_is_averaged_and_16k_is_resampled_to_24k() {
        // Left 1000, right 3000: mono 2000. One second at 16 kHz is one at 24 kHz.
        let stereo: Vec<i16> = (0..16_000).flat_map(|_| [1000, 3000]).collect();
        let pcm = read_wav(&wav(16_000, 2, &stereo)).unwrap();
        assert_eq!(pcm.len(), 24_000 * 2);
        assert!(pcm.chunks_exact(2).all(|s| i16::from_le_bytes([s[0], s[1]]) == 2000));
    }

    #[test]
    fn a_large_metadata_chunk_is_skipped_not_refused() {
        let mut bytes = wav(24_000, 1, &[9, 8, 7]);
        let junk = [b"JUNK".as_slice(), &(70_000u32).to_le_bytes(), &vec![0u8; 70_000]].concat();
        bytes.splice(36..36, junk);
        fix_riff(&mut bytes);
        assert_eq!(read_wav(&bytes).unwrap(), to_bytes(&[9, 8, 7]));
    }

    #[test]
    fn extra_chunks_before_the_data_are_skipped() {
        let mut bytes = wav(24_000, 1, &[5, 6, 7]);
        // Insert an odd-sized LIST chunk (padded) after fmt.
        let list = [b"LIST".as_slice(), &3u32.to_le_bytes(), b"abc\0"].concat();
        bytes.splice(36..36, list);
        fix_riff(&mut bytes);
        assert_eq!(read_wav(&bytes).unwrap(), to_bytes(&[5, 6, 7]));
    }

    #[test]
    fn refuses_what_it_cannot_send() {
        assert_eq!(read_wav(b"hello").unwrap_err(), "not a WAV file");
        let mut eight_bit = wav(24_000, 1, &[0]);
        eight_bit[34] = 8;
        assert_eq!(read_wav(&eight_bit).unwrap_err(), "WAV must be 16-bit PCM");
        let long = wav(8_000, 1, &vec![0; 8_000 * 121]);
        assert_eq!(read_wav(&long).unwrap_err(), "WAV is longer than 120 s");
        let mut header_only = wav(24_000, 1, &[])[..36].to_vec();
        fix_riff(&mut header_only);
        assert_eq!(read_wav(&header_only).unwrap_err(), "WAV has no audio data");
        // Declares more audio than it holds: the end of the request is missing.
        let full = wav(24_000, 1, &[1, 2, 3, 4]);
        assert_eq!(read_wav(&full[..full.len() - 2]).unwrap_err(), "WAV is cut short");
        // Stereo data ending after one channel's sample.
        let mut odd = wav(24_000, 2, &[1, 2, 3, 4]);
        odd.truncate(odd.len() - 2);
        odd[40..44].copy_from_slice(&6u32.to_le_bytes());
        fix_riff(&mut odd);
        assert_eq!(read_wav(&odd).unwrap_err(), "WAV ends partway through a sample");
        // A data chunk running past the RIFF container into trailing bytes.
        let mut past = wav(24_000, 1, &[1, 2]);
        past[40..44].copy_from_slice(&8u32.to_le_bytes());
        past.extend_from_slice(&[0; 4]);
        assert_eq!(read_wav(&past).unwrap_err(), "WAV is cut short");
        // Trailing bytes after a well-formed container are ignored.
        let mut trailing = wav(24_000, 1, &[1, 2]);
        trailing.extend_from_slice(&[7; 6]);
        assert_eq!(read_wav(&trailing).unwrap(), to_bytes(&[1, 2]));
    }

    #[test]
    fn a_file_is_bounded_by_its_header_before_its_audio_is_read() {
        let dir = std::env::temp_dir().join(format!("voice-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("a.wav");
        std::fs::write(&path, wav(16_000, 1, &[100; 16])).unwrap();
        assert_eq!(read_wav_file(&path).unwrap().len(), 24 * 2);
        // A header claiming three minutes is refused without reading them.
        let mut long = wav(8_000, 1, &[]);
        long[40..44].copy_from_slice(&(8_000u32 * 2 * 180).to_le_bytes());
        long[4..8].copy_from_slice(&(36u32 + 8_000 * 2 * 180).to_le_bytes());
        std::fs::write(&path, &long).unwrap();
        let f = std::fs::OpenOptions::new().write(true).open(&path).unwrap();
        f.set_len(44 + 8_000 * 2 * 180).unwrap(); // sparse: nothing to read
        assert_eq!(read_wav_file(&path).unwrap_err(), "WAV is longer than 120 s");
        assert_eq!(read_wav_file(&dir).unwrap_err(), "not a regular file");
        #[cfg(unix)]
        {
            // A FIFO with no writer: refused at once, never opened.
            let fifo = dir.join("fifo.wav");
            assert!(
                std::process::Command::new("mkfifo")
                    .arg(&fifo)
                    .status()
                    .unwrap()
                    .success()
            );
            let (tx, rx) = std::sync::mpsc::channel();
            let p = fifo.clone();
            std::thread::spawn(move || tx.send(read_wav_file(&p)).unwrap());
            let got = rx
                .recv_timeout(std::time::Duration::from_secs(2))
                .expect("did not block");
            assert_eq!(got.unwrap_err(), "not a regular file");
        }
        assert_eq!(read_wav(&wav(24_000, 1, &[])).unwrap_err(), "WAV has no audio data");
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn downsampling_filters_out_what_would_alias() {
        let tone = |hz: f64| -> Vec<i16> {
            (0..48_000)
                .map(|i| ((i as f64 * hz * std::f64::consts::TAU / 48_000.0).sin() * 10_000.0) as i16)
                .collect()
        };
        let rms = |s: &[i16]| (s.iter().map(|&x| f64::from(x).powi(2)).sum::<f64>() / s.len() as f64).sqrt();
        // 18 kHz is above 24 kHz's Nyquist (12 kHz): it would fold to 6 kHz.
        let high = resample(&tone(18_000.0), 48_000, 24_000);
        let speech = resample(&tone(1_000.0), 48_000, 24_000);
        assert_eq!((high.len(), speech.len()), (24_000, 24_000));
        assert!(rms(&high) < 100.0, "aliased energy {}", rms(&high));
        assert!(rms(&speech) > 6_500.0, "speech band kept {}", rms(&speech));
    }

    #[test]
    fn chunks_are_100_ms() {
        assert_eq!(CHUNK_BYTES, 4_800);
    }
}
