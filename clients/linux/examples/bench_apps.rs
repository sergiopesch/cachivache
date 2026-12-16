//! Time app lookup for `open "<name>"`: a full read of every desktop entry
//! (what each `open` did before the index) against the cached index.
//!
//!     cargo run --release -p freefall-linux --example bench_apps -- [runs] [name]

use std::path::PathBuf;
use std::time::Instant;

use freefall_client_core::backend::OpenScope;
use freefall_linux::apps::{AppIndex, app_dirs, load_apps, resolve};

/// Median (mean of the middle two when even) and nearest-rank p95.
fn stats(mut us: Vec<f64>) -> (f64, f64) {
    us.sort_by(|a, b| a.total_cmp(b));
    let n = us.len();
    let median = if n % 2 == 0 {
        (us[n / 2 - 1] + us[n / 2]) / 2.0
    } else {
        us[n / 2]
    };
    (median, us[(0.95 * n as f64).ceil() as usize - 1])
}

fn main() {
    let mut args = std::env::args().skip(1);
    let runs: usize = args.next().and_then(|a| a.parse().ok()).unwrap_or(50);
    if runs == 0 {
        eprintln!("runs must be at least 1");
        std::process::exit(2);
    }
    let name = args.next().unwrap_or_else(|| "Files".into());
    let home = std::env::var_os("HOME").map(PathBuf::from).expect("HOME");
    let dirs = app_dirs(
        &home,
        std::env::var("XDG_DATA_HOME").ok().as_deref(),
        std::env::var("XDG_DATA_DIRS").ok().as_deref(),
    );
    let mut full = Vec::new();
    let mut count = 0;
    for _ in 0..runs {
        let t = Instant::now();
        let apps = load_apps(&dirs);
        let _ = resolve(&name, &apps, &[]);
        full.push(t.elapsed().as_secs_f64() * 1e6);
        count = apps.len();
    }
    let mut index = AppIndex::default();
    index.apps(&dirs);
    let mut cached = Vec::new();
    for _ in 0..runs {
        let t = Instant::now();
        let _ = index.resolve(&dirs, &name, &[], OpenScope::Normal);
        cached.push(t.elapsed().as_secs_f64() * 1e6);
    }
    let (fm, fp) = stats(full);
    let (cm, cp) = stats(cached);
    println!("{count} apps, {runs} runs, lookup of {name:?}");
    println!("full read: median {fm:.0} us, p95 {fp:.0} us");
    println!("index:     median {cm:.0} us, p95 {cp:.0} us");
    println!("speedup:   {:.0}x (median)", fm / cm);
}
