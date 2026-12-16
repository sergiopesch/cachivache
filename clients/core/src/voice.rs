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

/// The speech in a WAV file (PCM16, any rate, any channel count) as PCM16
/// mono at 24 kHz: channels averaged, then resampled linearly. Refused:
/// anything that is not 16-bit PCM, or longer than [`MAX_SECONDS`].
pub fn read_wav(bytes: &[u8]) -> Result<Vec<u8>, String> {
    if bytes.len() < 12 || &bytes[0..4] != b"RIFF" || &bytes[8..12] != b"WAVE" {
        return Err("not a WAV file".into());
    }
    let mut format: Option<(u16, u32)> = None;
    let mut at = 12;
    while at + 8 <= bytes.len() {
        let id = &bytes[at..at + 4];
        let size = u32::from_le_bytes(bytes[at + 4..at + 8].try_into().unwrap()) as usize;
        let body = &bytes[at + 8..(at + 8).saturating_add(size).min(bytes.len())];
        match id {
            b"fmt " => format = Some(wav_format(body)?),
            b"data" => {
                let (channels, rate) = format.ok_or("WAV data comes before its format")?;
                let frames = body.len() / 2 / channels as usize;
                if frames as u64 > u64::from(rate) * u64::from(MAX_SECONDS) {
                    return Err(format!("WAV is longer than {MAX_SECONDS} s"));
                }
                let mono = downmix(body, channels);
                return Ok(to_bytes(&resample(&mono, rate, RATE)));
            }
            _ => {}
        }
        // Chunks are padded to an even size.
        at = at.saturating_add(8).saturating_add(size).saturating_add(size & 1);
    }
    Err("WAV has no audio data".into())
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
    // 0xFFFE (extensible) names its real format in a sub-format GUID whose
    // first two bytes are the plain tag.
    let pcm = tag == 1 || (tag == 0xFFFE && fmt.len() >= 26 && u16::from_le_bytes([fmt[24], fmt[25]]) == 1);
    if !pcm || bits != 16 {
        return Err("WAV must be 16-bit PCM".into());
    }
    if channels == 0 || !(8_000..=192_000).contains(&rate) {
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

/// Linear interpolation from `from` Hz to `to` Hz. Enough for speech
/// recognition, which band-limits again inside the model.
pub fn resample(samples: &[i16], from: u32, to: u32) -> Vec<i16> {
    if from == to || samples.is_empty() {
        return samples.to_vec();
    }
    let out_len = (samples.len() as u64 * u64::from(to) / u64::from(from)) as usize;
    let step = f64::from(from) / f64::from(to);
    (0..out_len)
        .map(|i| {
            let pos = i as f64 * step;
            let j = pos as usize;
            let frac = pos - j as f64;
            let a = f64::from(samples[j]);
            let b = f64::from(*samples.get(j + 1).unwrap_or(&samples[j]));
            (a + (b - a) * frac).round() as i16
        })
        .collect()
}

pub fn to_bytes(samples: &[i16]) -> Vec<u8> {
    samples.iter().flat_map(|s| s.to_le_bytes()).collect()
}

#[cfg(test)]
mod tests {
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
    fn extra_chunks_before_the_data_are_skipped() {
        let mut bytes = wav(24_000, 1, &[5, 6, 7]);
        // Insert an odd-sized LIST chunk (padded) after fmt.
        let list = [b"LIST".as_slice(), &3u32.to_le_bytes(), b"abc\0"].concat();
        bytes.splice(36..36, list);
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
        let header_only = &wav(24_000, 1, &[])[..36];
        assert_eq!(read_wav(header_only).unwrap_err(), "WAV has no audio data");
    }

    #[test]
    fn chunks_are_100_ms() {
        assert_eq!(CHUNK_BYTES, 4_800);
    }
}
