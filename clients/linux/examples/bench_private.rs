//! Time X11 Private-mode capture of a running app (`windows` then `grab`),
//! as the client does for every frame. Run by `scripts/bench-private.sh`
//! against the GTK fixture under another app on Xvfb; nothing on a real
//! screen is read.
//!
//!     FREEFALL_FIXTURE_STATUS=status.json cargo run --release -p freefall-linux --example bench_private -- [runs]

#[cfg(target_os = "linux")]
mod linux {
    use std::time::Instant;

    use freefall_client_core::backend::Capture;
    use freefall_client_core::privacy::{CaptureScope, ProcessProbe, TargetBinding, plan_capture};
    use freefall_linux::proc::ProcProbe;
    use freefall_linux::x11::{X11, X11Capture};

    /// Median (mean of the middle two when even) and nearest-rank p95.
    fn stats(mut v: Vec<f64>) -> String {
        v.sort_by(|a, b| a.total_cmp(b));
        let n = v.len();
        let median = if n % 2 == 0 {
            (v[n / 2 - 1] + v[n / 2]) / 2.0
        } else {
            v[n / 2]
        };
        format!(
            "median {median:6.2} ms, p95 {:6.2} ms",
            v[(0.95 * n as f64).ceil() as usize - 1]
        )
    }

    pub fn main() {
        let runs: usize = std::env::args().nth(1).and_then(|a| a.parse().ok()).unwrap_or(20);
        assert!(runs > 0, "runs must be at least 1");
        let status = std::env::var("FREEFALL_FIXTURE_STATUS").expect("FREEFALL_FIXTURE_STATUS");
        let text = std::fs::read_to_string(status).unwrap();
        let pid = serde_json::from_str::<serde_json::Value>(&text).unwrap()["pid"]
            .as_u64()
            .unwrap() as u32;
        let target = TargetBinding {
            pid,
            start_time: ProcProbe.start_time(pid).expect("fixture is running"),
        };
        let scope = CaptureScope::Private {
            display: 1,
            binding: target,
            name: "freefall-fixture".into(),
        };
        let t = Instant::now();
        let mut capture = X11Capture::new(X11::connect().unwrap(), Some(target)).unwrap();
        let bounds = capture.display_bounds(1).unwrap();
        let mut listings = 0;
        while !capture.windows().iter().any(|w| w.owner == target && w.on_screen) {
            listings += 1;
            assert!(t.elapsed().as_secs() < 5, "the target never counted as painted");
        }
        let first = t.elapsed().as_secs_f64() * 1e3;
        let (mut list, mut grab, mut both) = (Vec::new(), Vec::new(), Vec::new());
        for _ in 0..runs {
            let t0 = Instant::now();
            let windows = capture.windows();
            let t1 = Instant::now();
            let plan = plan_capture(&scope, bounds, &windows).unwrap();
            capture.grab(1, &plan).unwrap();
            let t2 = Instant::now();
            list.push((t1 - t0).as_secs_f64() * 1e3);
            grab.push((t2 - t1).as_secs_f64() * 1e3);
            both.push((t2 - t0).as_secs_f64() * 1e3);
        }
        println!(
            "first painted listing: {first:.2} ms after {} unpainted listings",
            listings
        );
        println!("{runs} runs, listing: {}", stats(list));
        println!("{runs} runs, grab:    {}", stats(grab));
        println!("{runs} runs, both:    {}", stats(both));
    }
}

#[cfg(target_os = "linux")]
fn main() {
    linux::main();
}

#[cfg(not(target_os = "linux"))]
fn main() {
    eprintln!("bench_private runs on Linux only");
}
