//! One diagnostic per capture session, using pixel dimensions only.

use freefall_client_core::backend::Frame;

#[derive(Default)]
pub(crate) struct CaptureLog {
    reported: bool,
}

impl CaptureLog {
    /// Call only after a successful encode. The backend owns this state so
    /// a later session in the same process gets its own first frame.
    pub fn report(&mut self, backend: &str, display: u32, source: [u32; 2], frame: &Frame) {
        if let Some(line) = self.first_line(backend, display, source, frame) {
            eprintln!("{line}");
        }
    }

    fn first_line(&mut self, backend: &str, display: u32, [w, h]: [u32; 2], frame: &Frame) -> Option<String> {
        if self.reported {
            return None;
        }
        self.reported = true;
        Some(format!(
            "capture: {backend}, display {display}, {w}x{h} -> frame {}x{}",
            frame.width, frame.height
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use freefall_client_core::backend::Capture;
    use freefall_client_core::fakes::FakeCapture;
    use freefall_client_core::privacy::{CaptureScope, plan_capture};

    #[test]
    fn logs_source_and_encoded_pixels_once_per_session() {
        let mut capture = FakeCapture::new();
        let scope = CaptureScope::FullScreen { display: 1 };
        let plan = plan_capture(&scope, capture.display_bounds(1).unwrap(), &[]).unwrap();
        for (backend, source, expected) in [
            (
                "X11",
                [1280, 800],
                "capture: X11, display 1, 1280x800 -> frame 1280x800",
            ),
            (
                "screencast portal",
                [3072, 1920],
                "capture: screencast portal, display 1, 3072x1920 -> frame 1280x800",
            ),
        ] {
            let mut log = CaptureLog::default();
            let first = capture.grab(1, &plan).unwrap();
            assert_eq!(log.first_line(backend, 1, source, &first).as_deref(), Some(expected));
            let next = capture.grab(1, &plan).unwrap();
            assert!(log.first_line(backend, 1, source, &next).is_none());
        }
    }
}
