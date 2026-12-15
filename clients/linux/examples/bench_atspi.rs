//! Time AT-SPI tree reads of a running app (`AtspiAx::tree`), as the client
//! does before every frame in Private mode. Run by `scripts/bench-atspi.sh`
//! against the GTK fixture on Xvfb; nothing on a real screen is read.
//!
//!     FREEFALL_FIXTURE_STATUS=status.json cargo run --release -p freefall-linux --example bench_atspi -- [runs]

#[cfg(target_os = "linux")]
mod linux {
    use std::time::Instant;

    use freefall_client_core::backend::Accessibility;
    use freefall_client_core::privacy::{ProcessProbe, TargetBinding, element_table};
    use freefall_linux::atspi_dbus::DbusSource;
    use freefall_linux::ax::AtspiAx;
    use freefall_linux::proc::ProcProbe;

    /// Median (mean of the middle two when even) and nearest-rank p95.
    fn stats(mut v: Vec<f64>) -> (f64, f64) {
        v.sort_by(|a, b| a.total_cmp(b));
        let n = v.len();
        let median = if n % 2 == 0 {
            (v[n / 2 - 1] + v[n / 2]) / 2.0
        } else {
            v[n / 2]
        };
        (median, v[(0.95 * n as f64).ceil() as usize - 1])
    }

    pub fn main() {
        let runs: usize = std::env::args().nth(1).and_then(|a| a.parse().ok()).unwrap_or(20);
        assert!(runs > 0, "runs must be at least 1");
        let status = std::env::var("FREEFALL_FIXTURE_STATUS").expect("FREEFALL_FIXTURE_STATUS");
        let text = std::fs::read_to_string(status).unwrap();
        let pid: u32 = serde_json::from_str::<serde_json::Value>(&text).unwrap()["pid"]
            .as_u64()
            .unwrap() as u32;
        let target = TargetBinding {
            pid,
            start_time: ProcProbe.start_time(pid).expect("fixture is running"),
        };
        let mut ax = AtspiAx::new(DbusSource::connect().unwrap(), Box::new(ProcProbe));
        let (region, frame) = ([0.0, 0.0, 1280.0, 800.0], [1280, 800]);
        let mut times = Vec::new();
        let mut listed = 0;
        for _ in 0..runs {
            let t = Instant::now();
            let tree = ax.tree(target, region, frame).unwrap();
            times.push(t.elapsed().as_secs_f64() * 1e3);
            listed = element_table(&tree, target, frame).0.len();
        }
        let (m, p) = stats(times);
        println!("{listed} elements listed, {runs} runs: median {m:.2} ms, p95 {p:.2} ms");
    }
}

#[cfg(target_os = "linux")]
fn main() {
    linux::main();
}

#[cfg(not(target_os = "linux"))]
fn main() {
    eprintln!("bench_atspi runs on Linux only");
}
