//! Local-only timings for the speed work (`project/workstreams/speed.md`).
//! Nothing here is sent to the brain or a model; the runner prints a summary.

use std::time::Instant;

/// Where the client's time went in one session, in milliseconds.
#[derive(Default, Debug, Clone, PartialEq)]
pub struct Timings {
    /// `Capture::grab`: from asking for a frame to having the JPEG.
    pub grab_ms: Vec<f64>,
    /// Sending the frame and its metadata.
    pub send_ms: Vec<f64>,
    /// Reading and sending the target's element table (Private mode).
    pub table_ms: Vec<f64>,
    /// JPEG size of each frame sent.
    pub frame_bytes: Vec<usize>,
    /// Running one command (after the brain sent it, before the result).
    pub command_ms: Vec<f64>,
}

/// Milliseconds since `t`.
pub fn ms(t: Instant) -> f64 {
    t.elapsed().as_secs_f64() * 1e3
}

/// Median (mean of the two middle values when even) and nearest-rank p95
/// of `xs`, or None when empty. Same definitions as `bench_live.py`.
pub fn median_p95(xs: &[f64]) -> Option<(f64, f64)> {
    if xs.is_empty() {
        return None;
    }
    let mut v = xs.to_vec();
    v.sort_by(|a, b| a.total_cmp(b));
    let n = v.len();
    let median = if n % 2 == 0 {
        (v[n / 2 - 1] + v[n / 2]) / 2.0
    } else {
        v[n / 2]
    };
    // Nearest rank: the smallest value with at least 95% of samples at or below it.
    let p95 = v[(0.95 * n as f64).ceil() as usize - 1];
    Some((median, p95))
}

impl Timings {
    /// One line: `timing: grab 12.0/15.1 ms (n=3) ...` as median/p95.
    /// Empty when nothing was timed.
    pub fn summary(&self) -> String {
        let mut parts = Vec::new();
        for (name, xs) in [
            ("grab", &self.grab_ms),
            ("send", &self.send_ms),
            ("table", &self.table_ms),
            ("command", &self.command_ms),
        ] {
            if let Some((m, p)) = median_p95(xs) {
                parts.push(format!("{name} {m:.1}/{p:.1} ms (n={})", xs.len()));
            }
        }
        let kb: Vec<f64> = self.frame_bytes.iter().map(|b| *b as f64 / 1024.0).collect();
        if let Some((m, p)) = median_p95(&kb) {
            parts.push(format!("frame {m:.0}/{p:.0} KiB"));
        }
        if parts.is_empty() {
            return String::new();
        }
        format!("timing (median/p95): {}", parts.join(", "))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn summarises_median_and_p95() {
        assert_eq!(median_p95(&[]), None);
        let xs: Vec<f64> = (1..=20).map(f64::from).collect();
        assert_eq!(median_p95(&xs), Some((10.5, 19.0)));
        let xs: Vec<f64> = (1..=32).map(f64::from).collect();
        assert_eq!(median_p95(&xs), Some((16.5, 31.0)));
        assert_eq!(median_p95(&[4.0]), Some((4.0, 4.0)));
        let t = Timings {
            grab_ms: vec![10.0, 20.0, 30.0],
            frame_bytes: vec![2048],
            ..Default::default()
        };
        assert_eq!(
            t.summary(),
            "timing (median/p95): grab 20.0/30.0 ms (n=3), frame 2/2 KiB"
        );
        assert_eq!(Timings::default().summary(), "");
    }
}
