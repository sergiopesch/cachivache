//! Pixels: X11 ZPixmap (or PipeWire BGRx/RGBx) rows to RGB, a black canvas
//! that only the target's windows are pasted on (Private mode), downscaling
//! and JPEG. Pure, so it is tested on any OS.

/// How one pixel is laid out in the source image.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PixelFormat {
    /// 24 or 32 (X11 depth 24 and 32 visuals use 32; some servers pack 24).
    pub bits_per_pixel: u8,
    pub red_mask: u32,
    pub green_mask: u32,
    pub blue_mask: u32,
    /// Image byte order: true for LSBFirst (little endian).
    pub lsb_first: bool,
}

impl PixelFormat {
    /// The common X11 TrueColor layout on little-endian machines (BGRX bytes).
    pub const BGRX: PixelFormat = PixelFormat {
        bits_per_pixel: 32,
        red_mask: 0x00ff_0000,
        green_mask: 0x0000_ff00,
        blue_mask: 0x0000_00ff,
        lsb_first: true,
    };
    /// Tightly packed RGB bytes, as in a [`Canvas`].
    pub const RGB: PixelFormat = PixelFormat {
        bits_per_pixel: 24,
        red_mask: 0x00ff_0000,
        green_mask: 0x0000_ff00,
        blue_mask: 0x0000_00ff,
        lsb_first: false,
    };
    /// PipeWire `RGBx` / `RGBA` (bytes R, G, B, X).
    pub const RGBX: PixelFormat = PixelFormat {
        bits_per_pixel: 32,
        red_mask: 0x0000_00ff,
        green_mask: 0x0000_ff00,
        blue_mask: 0x00ff_0000,
        lsb_first: true,
    };
}

fn channel(pixel: u32, mask: u32) -> u8 {
    if mask == 0 {
        return 0;
    }
    let shift = mask.trailing_zeros();
    let bits = (mask >> shift).count_ones();
    let v = (pixel & mask) >> shift;
    if bits >= 8 {
        (v >> (bits - 8)) as u8
    } else {
        ((v * 255) / ((1 << bits) - 1)) as u8
    }
}

/// Rows of `stride` bytes to tightly packed RGB.
pub fn to_rgb(data: &[u8], width: u32, height: u32, stride: usize, f: PixelFormat) -> Result<Vec<u8>, String> {
    let bytes = match f.bits_per_pixel {
        32 => 4,
        24 => 3,
        other => return Err(format!("unsupported pixel size: {other} bits")),
    };
    let (w, h) = (width as usize, height as usize);
    if stride < w * bytes || data.len() < stride * h.saturating_sub(1) + w * bytes {
        return Err("short image".into());
    }
    let mut out = Vec::with_capacity(w * h * 3);
    for y in 0..h {
        let row = &data[y * stride..y * stride + w * bytes];
        for px in row.chunks_exact(bytes) {
            let mut v = 0u32;
            for (i, b) in px.iter().enumerate() {
                let shift = if f.lsb_first { 8 * i } else { 8 * (bytes - 1 - i) };
                v |= (*b as u32) << shift;
            }
            out.extend_from_slice(&[
                channel(v, f.red_mask),
                channel(v, f.green_mask),
                channel(v, f.blue_mask),
            ]);
        }
    }
    Ok(out)
}

/// X11 scanline length in bytes for a ZPixmap row.
pub fn x11_stride(width: u32, bits_per_pixel: u8, scanline_pad: u8) -> usize {
    let bits = width as usize * bits_per_pixel as usize;
    let pad = scanline_pad.max(8) as usize;
    bits.div_ceil(pad) * pad / 8
}

/// Re-encodes a frame only when its pixels changed. Agents wait on the
/// screen far more than it changes, and comparing the pixels costs a
/// fraction of encoding them; the bytes sent are identical either way.
#[derive(Default)]
pub struct JpegCache {
    last: Option<(Canvas, u8, Vec<u8>)>,
}

impl JpegCache {
    pub fn encode(&mut self, canvas: Canvas, quality: u8) -> Result<Vec<u8>, String> {
        if let Some((prev, q, jpeg)) = &self.last
            && *q == quality
            && *prev == canvas
        {
            return Ok(jpeg.clone());
        }
        let jpeg = canvas.jpeg(quality)?;
        self.last = Some((canvas, quality, jpeg.clone()));
        Ok(jpeg)
    }
}

/// An RGB image. Private-mode frames start black: only the target's pixels
/// are pasted in, so nothing else can show.
#[derive(Debug, Clone, PartialEq)]
pub struct Canvas {
    pub width: u32,
    pub height: u32,
    pub rgb: Vec<u8>,
}

impl Canvas {
    pub fn black(width: u32, height: u32) -> Canvas {
        Canvas {
            width,
            height,
            rgb: vec![0; width as usize * height as usize * 3],
        }
    }

    /// Paste `src` (RGB, `sw` x `sh`) with its top-left at (`dx`, `dy`) in
    /// canvas pixels, writing only inside `clip` (`[x, y, w, h]`, canvas
    /// pixels). Returns the number of pixels written.
    pub fn paste(&mut self, src: &[u8], sw: u32, sh: u32, dx: i64, dy: i64, clip: [i64; 4]) -> usize {
        let x1 = dx.max(clip[0]).max(0);
        let y1 = dy.max(clip[1]).max(0);
        let x2 = (dx + sw as i64).min(clip[0] + clip[2]).min(self.width as i64);
        let y2 = (dy + sh as i64).min(clip[1] + clip[3]).min(self.height as i64);
        if x2 <= x1 || y2 <= y1 || src.len() < sw as usize * sh as usize * 3 {
            return 0;
        }
        let n = (x2 - x1) as usize;
        for y in y1..y2 {
            let s = (((y - dy) as usize) * sw as usize + (x1 - dx) as usize) * 3;
            let d = ((y as usize) * self.width as usize + x1 as usize) * 3;
            self.rgb[d..d + n * 3].copy_from_slice(&src[s..s + n * 3]);
        }
        n * (y2 - y1) as usize
    }

    /// Box-average down by an integer factor so the width is at most `max_w`.
    pub fn fit_width(self, max_w: u32) -> Canvas {
        if self.width <= max_w || max_w == 0 {
            return self;
        }
        let k = self.width.div_ceil(max_w) as usize;
        let (w, h) = (self.width as usize / k, self.height as usize / k);
        let mut rgb = vec![0u8; w * h * 3];
        for y in 0..h {
            for x in 0..w {
                let mut sum = [0u32; 3];
                for yy in 0..k {
                    let row = (y * k + yy) * self.width as usize;
                    for xx in 0..k {
                        let p = (row + x * k + xx) * 3;
                        for (s, v) in sum.iter_mut().zip(&self.rgb[p..p + 3]) {
                            *s += *v as u32;
                        }
                    }
                }
                let d = (y * w + x) * 3;
                for (out, s) in rgb[d..d + 3].iter_mut().zip(sum) {
                    *out = (s / (k * k) as u32) as u8;
                }
            }
        }
        Canvas {
            width: w as u32,
            height: h as u32,
            rgb,
        }
    }

    /// Encode as JPEG, in horizontal strips on every core.
    ///
    /// Each strip is a whole number of MCU rows, encoded on its own
    /// with the same tables, and the scans are joined with restart markers:
    /// the result is the same file a single encoder writes with that
    /// restart interval, which every decoder reads.
    pub fn jpeg(&self, quality: u8) -> Result<Vec<u8>, String> {
        let threads = std::thread::available_parallelism().map_or(1, |n| n.get());
        self.jpeg_strips(quality, threads)
    }

    /// `jpeg` with at most `strips` strips (1 encodes in one go, no restart markers).
    pub fn jpeg_strips(&self, quality: u8, strips: usize) -> Result<Vec<u8>, String> {
        let (Ok(w), Ok(h)) = (u16::try_from(self.width), u16::try_from(self.height)) else {
            return Err("frame too large for JPEG".into());
        };
        if w == 0 || h == 0 || self.rgb.len() != w as usize * h as usize * 3 {
            return Err(format!("jpeg: bad canvas {w}x{h} with {} bytes", self.rgb.len()));
        }
        // The MCU is 16x16 when the encoder subsamples chroma 2x2, else 8x8.
        let mcu = match jpeg_encoder::Encoder::new(Vec::new(), quality).sampling_factor() {
            jpeg_encoder::SamplingFactor::F_2_2 => 16,
            jpeg_encoder::SamplingFactor::F_1_1 => 8,
            _ => return encode_jpeg(&self.rgb, w, h, quality),
        };
        let mcu_rows = (h as usize).div_ceil(mcu);
        let rows_per = mcu_rows.div_ceil(strips.clamp(1, mcu_rows));
        let interval = u16::try_from((w as usize).div_ceil(mcu) * rows_per);
        let (Ok(interval), true) = (interval, rows_per < mcu_rows) else {
            return encode_jpeg(&self.rgb, w, h, quality);
        };
        let strip_bytes = rows_per * mcu * w as usize * 3;
        let parts: Vec<Result<Vec<u8>, String>> = std::thread::scope(|scope| {
            let jobs: Vec<_> = self
                .rgb
                .chunks(strip_bytes)
                .map(|rgb| {
                    let rows = (rgb.len() / (w as usize * 3)) as u16;
                    scope.spawn(move || encode_jpeg(rgb, w, rows, quality))
                })
                .collect();
            jobs.into_iter()
                .map(|j| j.join().unwrap_or_else(|_| Err("jpeg: encoder panicked".into())))
                .collect()
        });
        let parts = parts.into_iter().collect::<Result<Vec<_>, _>>()?;
        join_strips(&parts, h, interval)
    }
}

fn encode_jpeg(rgb: &[u8], w: u16, h: u16, quality: u8) -> Result<Vec<u8>, String> {
    let mut out = Vec::with_capacity(rgb.len() / 8);
    jpeg_encoder::Encoder::new(&mut out, quality)
        .encode(rgb, w, h, jpeg_encoder::ColorType::Rgb)
        .map_err(|e| format!("jpeg: {e}"))?;
    Ok(out)
}

/// The offsets of the SOF0 segment and of the SOS segment and its end.
fn jpeg_layout(jpeg: &[u8]) -> Option<(usize, usize, usize)> {
    let (mut at, mut sof) = (2, None);
    while at + 4 <= jpeg.len() && jpeg[at] == 0xff {
        let len = u16::from_be_bytes([jpeg[at + 2], jpeg[at + 3]]) as usize;
        match jpeg[at + 1] {
            0xc0 => sof = Some(at),
            0xda => return Some((sof?, at, at + 2 + len)),
            _ => {}
        }
        at += 2 + len;
    }
    None
}

/// One JPEG from strips encoded separately: the first strip's headers with
/// the full height and a restart interval, then every strip's scan, each
/// after the first behind the next RSTn marker.
fn join_strips(parts: &[Vec<u8>], height: u16, interval: u16) -> Result<Vec<u8>, String> {
    let bad = || "jpeg: unexpected encoder output".to_string();
    let first = parts.first().ok_or_else(bad)?;
    let (sof, sos, _) = jpeg_layout(first).ok_or_else(bad)?;
    let mut out = Vec::with_capacity(parts.iter().map(Vec::len).sum::<usize>() + 64);
    out.extend_from_slice(&first[..sos]);
    out[sof + 5..sof + 7].copy_from_slice(&height.to_be_bytes());
    out.extend_from_slice(&[0xff, 0xdd, 0, 4]);
    out.extend_from_slice(&interval.to_be_bytes());
    for (i, part) in parts.iter().enumerate() {
        let (_, sos, scan) = jpeg_layout(part).ok_or_else(bad)?;
        if !part.ends_with(&[0xff, 0xd9]) {
            return Err(bad());
        }
        if i == 0 {
            out.extend_from_slice(&part[sos..scan]);
        } else {
            out.extend_from_slice(&[0xff, 0xd0 + ((i - 1) % 8) as u8]);
        }
        out.extend_from_slice(&part[scan..part.len() - 2]);
    }
    out.extend_from_slice(&[0xff, 0xd9]);
    Ok(out)
}

/// Global points `[x, y, w, h]` to canvas pixels for a canvas showing `region`.
pub fn to_canvas(rect: [f64; 4], region: [f64; 4], size: [u32; 2]) -> [i64; 4] {
    let sx = size[0] as f64 / region[2];
    let sy = size[1] as f64 / region[3];
    let x = ((rect[0] - region[0]) * sx).round() as i64;
    let y = ((rect[1] - region[1]) * sy).round() as i64;
    [x, y, (rect[2] * sx).round() as i64, (rect[3] * sy).round() as i64]
}

/// Frames wider than this are scaled down before encoding.
/// The capture pipeline in one call: the `region` (`[x, y, w, h]`, buffer
/// pixels; parts outside the buffer stay black) of a raw buffer, as RGB,
/// box-averaged down by an integer factor so the width is at most `max_w`.
///
/// One pass straight from the buffer, split across CPU cores: no full-size
/// RGB copy and no full-size canvas. Gives the same pixels as
/// [`frame_from_buffer_reference`] (converting, pasting, then `fit_width`).
pub fn frame_from_buffer(
    data: &[u8],
    width: u32,
    height: u32,
    stride: usize,
    f: PixelFormat,
    region: [i64; 4],
    max_w: u32,
) -> Result<Canvas, String> {
    let bytes = match f.bits_per_pixel {
        32 => 4,
        24 => 3,
        other => return Err(format!("unsupported pixel size: {other} bits")),
    };
    let (bw, bh) = (width as usize, height as usize);
    if stride < bw * bytes || data.len() < stride * bh.saturating_sub(1) + bw * bytes {
        return Err("short image".into());
    }
    let (rw, rh) = (region[2].max(1) as usize, region[3].max(1) as usize);
    let k = if rw as u32 <= max_w || max_w == 0 {
        1
    } else {
        rw.div_ceil(max_w as usize)
    };
    let (ow, oh) = (rw / k, rh / k);
    let mut rgb = vec![0u8; ow * oh * 3];
    if ow == 0 || oh == 0 {
        return Ok(Canvas {
            width: ow as u32,
            height: oh as u32,
            rgb,
        });
    }
    // Byte positions of R, G and B when each channel is one whole byte.
    let byte_of = |mask: u32| {
        if mask == 0 {
            return None; // a missing channel: the slow path makes it 0
        }
        let shift = mask.trailing_zeros();
        (mask >> shift == 0xff && shift % 8 == 0).then(|| {
            let i = (shift / 8) as usize;
            if f.lsb_first { i } else { bytes - 1 - i }
        })
    };
    let fast = match (byte_of(f.red_mask), byte_of(f.green_mask), byte_of(f.blue_mask)) {
        (Some(r), Some(g), Some(b)) if r < bytes && g < bytes && b < bytes => Some([r, g, b]),
        _ => None,
    };
    let pixel = |p: usize| -> [u32; 3] {
        let px = &data[p..p + bytes];
        match fast {
            Some([r, g, b]) => [px[r] as u32, px[g] as u32, px[b] as u32],
            None => {
                let mut v = 0u32;
                for (i, byte) in px.iter().enumerate() {
                    let shift = if f.lsb_first { 8 * i } else { 8 * (bytes - 1 - i) };
                    v |= (*byte as u32) << shift;
                }
                [
                    channel(v, f.red_mask) as u32,
                    channel(v, f.green_mask) as u32,
                    channel(v, f.blue_mask) as u32,
                ]
            }
        }
    };
    let area = (k * k) as u32;
    let row = |oy: usize, out: &mut [u8]| {
        for ox in 0..ow {
            let mut sum = [0u32; 3];
            for yy in 0..k {
                let sy = region[1] + (oy * k + yy) as i64;
                if sy < 0 || sy >= bh as i64 {
                    continue;
                }
                let line = sy as usize * stride;
                for xx in 0..k {
                    let sx = region[0] + (ox * k + xx) as i64;
                    if sx < 0 || sx >= bw as i64 {
                        continue;
                    }
                    let [r, g, b] = pixel(line + sx as usize * bytes);
                    sum[0] += r;
                    sum[1] += g;
                    sum[2] += b;
                }
            }
            let d = ox * 3;
            for (o, s) in out[d..d + 3].iter_mut().zip(sum) {
                *o = (s / area) as u8;
            }
        }
    };
    let threads = std::thread::available_parallelism()
        .map_or(1, |n| n.get())
        .min(oh)
        .max(1);
    let rows_per = oh.div_ceil(threads);
    std::thread::scope(|scope| {
        for (i, chunk) in rgb.chunks_mut(rows_per * ow * 3).enumerate() {
            let row = &row;
            scope.spawn(move || {
                for (j, out) in chunk.chunks_mut(ow * 3).enumerate() {
                    row(i * rows_per + j, out);
                }
            });
        }
    });
    Ok(Canvas {
        width: ow as u32,
        height: oh as u32,
        rgb,
    })
}

/// The pipeline as separate steps (convert everything, paste onto a black
/// canvas, then downscale): slower, kept to check [`frame_from_buffer`].
pub fn frame_from_buffer_reference(
    data: &[u8],
    width: u32,
    height: u32,
    stride: usize,
    f: PixelFormat,
    region: [i64; 4],
    max_w: u32,
) -> Result<Canvas, String> {
    let rgb = to_rgb(data, width, height, stride, f)?;
    let mut canvas = Canvas::black(region[2].max(1) as u32, region[3].max(1) as u32);
    canvas.paste(
        &rgb,
        width,
        height,
        -region[0],
        -region[1],
        [0, 0, region[2], region[3]],
    );
    Ok(canvas.fit_width(max_w))
}

pub const MAX_FRAME_WIDTH: u32 = 1920;
pub const JPEG_QUALITY: u8 = 70;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn converts_x11_and_pipewire_layouts() {
        // Two BGRX pixels: red, then blue; 4 bytes of row padding.
        let data = [0, 0, 255, 0, 255, 0, 0, 0, 9, 9, 9, 9];
        assert_eq!(
            to_rgb(&data, 2, 1, 12, PixelFormat::BGRX).unwrap(),
            vec![255, 0, 0, 0, 0, 255]
        );
        let rgbx = [10, 20, 30, 0];
        assert_eq!(to_rgb(&rgbx, 1, 1, 4, PixelFormat::RGBX).unwrap(), vec![10, 20, 30]);
        let msb = PixelFormat {
            lsb_first: false,
            ..PixelFormat::BGRX
        };
        assert_eq!(to_rgb(&[0, 1, 2, 3], 1, 1, 4, msb).unwrap(), vec![1, 2, 3]);
        let rgb565 = PixelFormat {
            bits_per_pixel: 32,
            red_mask: 0xf800,
            green_mask: 0x07e0,
            blue_mask: 0x1f,
            lsb_first: true,
        };
        assert_eq!(
            to_rgb(&[0xff, 0xff, 0, 0], 1, 1, 4, rgb565).unwrap(),
            vec![255, 255, 255]
        );
        assert!(
            to_rgb(&data, 4, 1, 12, PixelFormat::BGRX).is_err(),
            "row longer than the stride"
        );
        assert!(to_rgb(&data, 3, 2, 12, PixelFormat::BGRX).is_err(), "short image");
        assert!(
            to_rgb(
                &data,
                1,
                1,
                4,
                PixelFormat {
                    bits_per_pixel: 16,
                    ..PixelFormat::BGRX
                }
            )
            .is_err()
        );
        assert_eq!(x11_stride(3, 32, 32), 12);
        assert_eq!(x11_stride(3, 24, 32), 12);
    }

    #[test]
    fn paste_writes_only_inside_the_clip() {
        let mut c = Canvas::black(4, 4);
        let white = vec![255u8; 3 * 3 * 3];
        // A 3x3 window at (1,1), but only its top-left 2x2 is the target's.
        assert_eq!(c.paste(&white, 3, 3, 1, 1, [1, 1, 2, 2]), 4);
        let lit: Vec<usize> = (0..16).filter(|i| c.rgb[i * 3] == 255).collect();
        assert_eq!(lit, vec![5, 6, 9, 10]);
        assert_eq!(c.paste(&white, 3, 3, 10, 10, [0, 0, 4, 4]), 0, "outside the canvas");
        assert_eq!(c.paste(&white[..5], 3, 3, 0, 0, [0, 0, 4, 4]), 0, "short source");
    }

    #[test]
    fn downscales_and_encodes_jpeg() {
        let mut c = Canvas::black(8, 4);
        c.rgb.iter_mut().step_by(3).for_each(|r| *r = 200);
        let small = c.fit_width(4);
        assert_eq!((small.width, small.height, small.rgb[0]), (4, 2, 200));
        let jpeg = small.jpeg(JPEG_QUALITY).unwrap();
        assert_eq!(&jpeg[..2], &[0xff, 0xd8]);
        assert_eq!(
            to_canvas([110.0, 120.0, 50.0, 40.0], [100.0, 100.0, 200.0, 100.0], [400, 200]),
            [20, 40, 100, 80]
        );
    }

    #[test]
    fn strip_encoding_writes_the_file_one_encoder_writes_with_restart_markers() {
        // Sizes that split evenly, leave a short last strip, or hold one MCU
        // row, on both sides of quality 90, where the encoder switches from
        // 4:2:0 (16x16 MCUs) to 4:4:4 (8x8).
        let sizes = [
            (64u32, 64u32, 4usize),
            (50, 75, 3),
            (33, 100, 16),
            (40, 16, 4),
            (17, 9, 2),
            (24, 8, 3),
        ];
        for ((w, h, strips), quality) in sizes.into_iter().flat_map(|c| [70u8, 89, 90, 95].map(|q| (c, q))) {
            let mut c = Canvas::black(w, h);
            let mut seed = w * 31 + h;
            for (i, v) in c.rgb.iter_mut().enumerate() {
                seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
                *v = if i % 7 == 0 {
                    (seed >> 24) as u8
                } else {
                    (i % 251) as u8
                };
            }
            let got = c.jpeg_strips(quality, strips).unwrap();
            let mcu = if quality < 90 { 16 } else { 8 };
            let mcu_rows = (h as usize).div_ceil(mcu);
            let rows_per = mcu_rows.div_ceil(strips.min(mcu_rows));
            let mut want = Vec::new();
            let mut enc = jpeg_encoder::Encoder::new(&mut want, quality);
            if rows_per < mcu_rows {
                enc.set_restart_interval(((w as usize).div_ceil(mcu) * rows_per) as u16);
            }
            enc.encode(&c.rgb, w as u16, h as u16, jpeg_encoder::ColorType::Rgb)
                .unwrap();
            assert!(got == want, "{w}x{h} in {strips} strips at quality {quality} differs");
            assert_eq!(c.jpeg_strips(quality, 1).unwrap(), c.jpeg_strips(quality, 0).unwrap());
        }
    }

    #[test]
    fn empty_or_short_canvases_are_errors_not_panics() {
        for (w, h) in [(0, 32), (32, 0), (0, 0)] {
            assert!(Canvas::black(w, h).jpeg_strips(JPEG_QUALITY, 2).is_err(), "{w}x{h}");
            assert!(Canvas::black(w, h).jpeg(JPEG_QUALITY).is_err(), "{w}x{h}");
        }
        let mut short = Canvas::black(32, 64);
        short.rgb.truncate(32 * 40 * 3);
        assert!(short.jpeg_strips(JPEG_QUALITY, 4).is_err());
        assert!(short.jpeg_strips(JPEG_QUALITY, 1).is_err());
    }

    #[test]
    fn the_one_pass_frame_matches_the_step_by_step_one() {
        // Odd sizes, offsets outside the buffer, every format and factor.
        let (w, h) = (37u32, 23u32);
        let mut seed = 7u32;
        for (f, bpp) in [
            (PixelFormat::BGRX, 4usize),
            (PixelFormat::RGBX, 4),
            (
                PixelFormat {
                    bits_per_pixel: 24,
                    red_mask: 0xff0000,
                    green_mask: 0xff00,
                    blue_mask: 0xff,
                    lsb_first: false,
                },
                3,
            ),
            (
                PixelFormat {
                    bits_per_pixel: 32,
                    red_mask: 0,
                    green_mask: 0x0000_ff00,
                    blue_mask: 0x0000_00ff,
                    lsb_first: true,
                },
                4,
            ),
            (
                PixelFormat {
                    bits_per_pixel: 32,
                    red_mask: 0x3ff0_0000,
                    green_mask: 0x000f_fc00,
                    blue_mask: 0x0000_03ff,
                    lsb_first: true,
                },
                4,
            ),
        ] {
            let stride = w as usize * bpp + 5;
            let data: Vec<u8> = (0..stride * h as usize)
                .map(|_| {
                    seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
                    (seed >> 24) as u8
                })
                .collect();
            for region in [[0, 0, 37, 23], [-5, -3, 40, 30], [10, 4, 17, 9], [30, 20, 20, 20]] {
                for max_w in [0, 8, 13, 37, 100] {
                    let fast = frame_from_buffer(&data, w, h, stride, f, region, max_w).unwrap();
                    let slow = frame_from_buffer_reference(&data, w, h, stride, f, region, max_w).unwrap();
                    assert_eq!(fast, slow, "{f:?} {region:?} {max_w}");
                }
            }
        }
    }
}

#[cfg(test)]
mod jpeg_cache_tests {
    use super::*;

    #[test]
    fn an_unchanged_frame_reuses_its_jpeg_and_any_change_re_encodes() {
        let mut c = Canvas::black(64, 48);
        c.rgb[100] = 200;
        let mut cache = JpegCache::default();
        let first = cache.encode(c.clone(), 89).unwrap();
        assert_eq!(first, c.jpeg(89).unwrap());
        assert_eq!(cache.encode(c.clone(), 89).unwrap(), first, "same pixels, same bytes");
        let mut changed = c.clone();
        changed.rgb[3000..3000 + 8 * 3].fill(255); // a visible stroke
        let second = cache.encode(changed.clone(), 89).unwrap();
        assert_eq!(second, changed.jpeg(89).unwrap(), "one pixel changed: encoded afresh");
        assert_ne!(second, first);
        assert_eq!(
            cache.encode(changed.clone(), 70).unwrap(),
            changed.jpeg(70).unwrap(),
            "quality is part of the key"
        );
        let smaller = Canvas::black(32, 48);
        assert_eq!(cache.encode(smaller.clone(), 70).unwrap(), smaller.jpeg(70).unwrap());
    }
}
