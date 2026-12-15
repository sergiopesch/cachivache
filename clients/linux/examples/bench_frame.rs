//! Time the frame pipeline (PipeWire buffer to JPEG) on a synthetic
//! screen-sized buffer, step by step, as `portal_dbus` runs it.
//!
//!     cargo run --release -p freefall-linux --example bench_frame -- [runs] [width] [height]

use std::time::Instant;

use freefall_linux::pixels::{self, Canvas, PixelFormat};

fn stats(mut v: Vec<f64>) -> String {
    v.sort_by(|a, b| a.total_cmp(b));
    let at = |q: f64| v[((v.len() as f64 - 1.0) * q).round() as usize];
    format!("median {:6.2} ms, p95 {:6.2} ms", at(0.5), at(0.95))
}

fn main() {
    let mut a = std::env::args().skip(1).map(|s| s.parse::<u32>().unwrap());
    let runs = a.next().unwrap_or(20) as usize;
    let (w, h) = (a.next().unwrap_or(3072), a.next().unwrap_or(1920));
    let stride = w as usize * 4;
    // A desktop-like picture: flat areas, gradients and some noise.
    let mut data = vec![0u8; stride * h as usize];
    let mut seed = 1u32;
    for y in 0..h as usize {
        for x in 0..w as usize {
            seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
            let p = y * stride + x * 4;
            let noisy = (x / 64 + y / 64) % 7 == 0;
            data[p] = if noisy { (seed >> 24) as u8 } else { (x % 256) as u8 };
            data[p + 1] = (y % 256) as u8;
            data[p + 2] = if (x / 200) % 2 == 0 { 230 } else { 40 };
        }
    }
    let (mut t_frame, mut t_jpeg, mut t_all) = (Vec::new(), Vec::new(), Vec::new());
    let mut bytes = 0;
    let mut size = (0, 0);
    for _ in 0..runs {
        let t0 = Instant::now();
        let canvas = pixels::frame_from_buffer(
            &data,
            w,
            h,
            stride,
            PixelFormat::BGRX,
            [0, 0, w as i64, h as i64],
            pixels::MAX_FRAME_WIDTH,
        )
        .unwrap();
        let t1 = Instant::now();
        let jpeg = canvas.jpeg(pixels::JPEG_QUALITY).unwrap();
        let t2 = Instant::now();
        t_frame.push((t1 - t0).as_secs_f64() * 1e3);
        t_jpeg.push((t2 - t1).as_secs_f64() * 1e3);
        t_all.push((t2 - t0).as_secs_f64() * 1e3);
        bytes = jpeg.len();
        size = (canvas.width, canvas.height);
        let _: &Canvas = &canvas;
    }
    println!(
        "{w}x{h} BGRx -> {}x{} JPEG {} KiB, {runs} runs",
        size.0,
        size.1,
        bytes / 1024
    );
    println!("to canvas + downscale: {}", stats(t_frame));
    println!("jpeg:                  {}", stats(t_jpeg));
    println!("total:                 {}", stats(t_all));
}
