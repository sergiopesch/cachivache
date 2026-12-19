//! Run with clients/linux/tests/stream_time/run.sh. No portal or session manager.
#![cfg(all(target_os = "linux", feature = "pipewire"))]

use freefall_linux::{portal_dbus::FrameSource, pw::PipeWireFrames};
use std::os::{fd::OwnedFd, unix::net::UnixStream};
use std::time::{Duration, Instant};

#[test]
#[ignore = "requires the private PipeWire fixture"]
fn timestamps_cross_the_stream() {
    // Every buffer arrives after this boundary. The producer backdates
    // one picture by five seconds, longer than this entire trial.
    let mask = Instant::now();
    let socket = std::env::var_os("TEST_STREAM_SOCKET").expect("run clients/linux/tests/stream_time/run.sh");
    let fd = OwnedFd::from(UnixStream::connect(socket).unwrap());
    // The fixture links the ports itself. There is no session manager.
    let frames = PipeWireFrames::start(fd.into(), u32::MAX).unwrap();
    let deadline = mask + Duration::from_secs(4);
    let mut seen = [false; 4];
    while Instant::now() < deadline {
        std::thread::sleep(Duration::from_millis(2));
        let Some(frame) = frames.latest() else { continue };
        assert_eq!((frame.width, frame.height, frame.stride), (16, 8, 64));
        assert_eq!(frame.data.len(), frame.stride * frame.height as usize);
        let marker = frame.data[0] as usize;
        assert!(marker < seen.len(), "unexpected marker {marker}");
        assert!(frame.data.iter().all(|&b| b == frame.data[0]));
        match marker {
            0 => assert!(frame.produced.unwrap() < mask, "delayed picture looked fresh"),
            1 | 2 => assert_eq!(frame.produced, None, "invalid or future timestamp"),
            3 => assert!(frame.produced.unwrap() >= mask, "new picture looked stale"),
            _ => unreachable!(),
        }
        seen[marker] = true;
        if seen == [true; 4] {
            return;
        }
    }
    panic!("missing stream cases, saw {seen:?}");
}
