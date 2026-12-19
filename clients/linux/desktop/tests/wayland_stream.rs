// Test-only companion to wayland_stream.mjs in a disposable headless Shell.
// The parent links exactly one synthetic area. Only times leave this process.
use freefall_linux::{pixels::PixelFormat, portal::monotonic_ns, portal_dbus::FrameSource, pw::PipeWireFrames};
use std::os::{fd::OwnedFd, unix::net::UnixStream};
use std::time::{Duration, Instant};

fn main() {
    assert_eq!(std::env::var("WAYLAND_DISPLAY").unwrap(), "cv-target-test");
    assert_eq!(std::env::var("GSETTINGS_BACKEND").unwrap(), "memory");
    let fd = OwnedFd::from(UnixStream::connect("/tmp/run/pipewire-0").unwrap());
    let frames = PipeWireFrames::start(fd.into(), u32::MAX).unwrap();
    let mut baseline = None;
    let mut last_visible = None;
    let start = Instant::now();
    while start.elapsed() < Duration::from_secs(6) {
        std::thread::sleep(Duration::from_millis(3));
        let Some(frame) = frames.latest() else { continue };
        assert_eq!((frame.width, frame.height), (320, 88));
        assert_eq!(frame.format, PixelFormat::BGRX);
        // Bracket the Instant with monotonic reads. The Shell timestamps
        // delivery with GLib.get_monotonic_time(), in microseconds.
        let lo = monotonic_ns();
        let now = Instant::now();
        let hi = monotonic_ns();
        let age = now
            .duration_since(frame.produced.expect("missing picture timestamp"))
            .as_nanos() as i64;
        let mut rgb = Vec::with_capacity(320 * 88);
        for row in frame.data.chunks(frame.stride).take(88) {
            rgb.extend(row[..320 * 4].chunks_exact(4).map(|p| [p[2], p[1], p[0]]));
        }
        assert_eq!(rgb.len(), 320 * 88);
        let state = match &baseline {
            None => {
                baseline = Some(rgb);
                "baseline"
            }
            Some(before) if *before != rgb => {
                let upper = (hi - age) / 1000;
                if let Some(last) = last_visible {
                    last_visible = Some(upper.max(last));
                    continue;
                }
                assert!(rgb.iter().filter(|p| **p == [24, 51, 69]).count() > rgb.len() / 2);
                last_visible = Some(upper);
                "visible"
            }
            Some(_) => {
                if let Some(last) = last_visible {
                    println!("retired {last} {}", (lo - age) / 1000);
                    return;
                }
                continue;
            }
        };
        println!("{state}");
    }
    panic!("missing stream transition");
}
