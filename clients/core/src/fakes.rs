//! Fake OS backends: a fixture frame, a scripted accessibility tree, an input
//! recorder. They run on any OS and never touch the real screen, pointer or
//! keyboard, so the whole client is testable on a Mac.

use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;

use crate::backend::{Accessibility, AxAction, Backends, Capture, Frame, Input, Launcher, OpenScope};
use crate::plan::{Held, PlannedEvent};
use crate::privacy::{AxNode, CapturePlan, ProcessProbe, TargetBinding, WindowInfo};
use crate::protocol::{AxElement, DisplayInfo, Mode};

/// 1280x800 JPEG: white, a blue button-sized block in the middle.
pub const FIXTURE_JPEG: &[u8] = include_bytes!("../fixtures/frame.jpg");
pub const FIXTURE_SIZE: [u32; 2] = [1280, 800];

pub struct FakeCapture {
    pub display: DisplayInfo,
    pub windows: Vec<WindowInfo>,
    /// The owner the next frames report (Private mode). None = full screen.
    pub owner: Option<TargetBinding>,
    pub grabs: Rc<RefCell<u32>>,
    /// Stands in for a buffered stream frame: when its pixels were acquired.
    pub buffered: Rc<std::cell::Cell<crate::backend::Acquired>>,
}

impl FakeCapture {
    pub fn new() -> Self {
        FakeCapture {
            display: DisplayInfo {
                id: 1,
                width_pt: 1280.0,
                height_pt: 800.0,
                scale: 1.0,
                origin: [0.0, 0.0],
            },
            windows: Vec::new(),
            owner: None,
            grabs: Rc::new(RefCell::new(0)),
            buffered: Rc::new(std::cell::Cell::new(crate::backend::Acquired::DuringGrab)),
        }
    }
}

impl Default for FakeCapture {
    fn default() -> Self {
        Self::new()
    }
}

impl Capture for FakeCapture {
    fn displays(&self) -> Vec<DisplayInfo> {
        vec![self.display.clone()]
    }
    fn display_bounds(&self, display: u32) -> Option<[f64; 4]> {
        (display == self.display.id).then_some([
            self.display.origin[0],
            self.display.origin[1],
            self.display.width_pt,
            self.display.height_pt,
        ])
    }
    fn windows(&self) -> Vec<WindowInfo> {
        self.windows.clone()
    }
    fn last_acquired(&self) -> crate::backend::Acquired {
        self.buffered.get()
    }
    fn grab(&mut self, _display: u32, plan: &CapturePlan) -> Result<Frame, String> {
        *self.grabs.borrow_mut() += 1;
        // The fixture stands in for whatever the plan allows; Private-mode
        // frames report the owner the test set.
        let owner = if plan.keep.is_some() { self.owner } else { None };
        Ok(Frame {
            jpeg: FIXTURE_JPEG.to_vec(),
            width: FIXTURE_SIZE[0],
            height: FIXTURE_SIZE[1],
            owner,
        })
    }
}

#[derive(Default)]
pub struct FakeAccessibility {
    pub tree: Rc<RefCell<Vec<AxNode>>>,
    pub acted: Rc<RefCell<Vec<(String, AxAction)>>>,
    pub reads: Rc<RefCell<Vec<TargetBinding>>>,
}

impl Accessibility for FakeAccessibility {
    fn tree(&mut self, target: TargetBinding, _region: [f64; 4], _frame: [u32; 2]) -> Result<Vec<AxNode>, String> {
        self.reads.borrow_mut().push(target);
        Ok(self.tree.borrow().clone())
    }
    fn act(&mut self, _target: TargetBinding, element: &AxElement, action: &AxAction) -> Result<&'static str, String> {
        let name = element.title.clone().or(element.label.clone()).unwrap_or_default();
        self.acted.borrow_mut().push((name, action.clone()));
        Ok(match action {
            AxAction::Press => "ax-press",
            AxAction::Focus => "ax-focus",
            AxAction::Insert(_) => "ax-insert",
        })
    }
}

/// Records what would be posted and what the agent would hold. `fail_after`
/// makes the next post stop after that many events, like a SendInput call
/// that Windows cuts short; the fake then releases, as a real backend must.
#[derive(Default)]
pub struct FakeInput {
    pub posted: Rc<RefCell<Vec<(Mode, PlannedEvent)>>>,
    pub held: Rc<RefCell<Held>>,
    /// Every release, with what it let go of.
    pub released: Rc<RefCell<Vec<Vec<String>>>>,
    pub fail_after: Rc<RefCell<Option<usize>>>,
}

impl Input for FakeInput {
    fn name(&self) -> &'static str {
        "fake"
    }
    fn post(
        &mut self,
        events: &[PlannedEvent],
        mode: Mode,
        target: Option<TargetBinding>,
    ) -> Result<&'static str, String> {
        assert!(
            !mode.posts_nothing(),
            "dry-run and guide must never reach an input backend"
        );
        let cut = self.fail_after.borrow_mut().take();
        for e in events.iter().take(cut.unwrap_or(usize::MAX)) {
            self.posted.borrow_mut().push((mode, e.clone()));
            self.held.borrow_mut().apply(e);
        }
        if cut.is_some_and(|n| n < events.len()) {
            self.release_all()?;
            return Err("input: blocked part way (fake)".into());
        }
        Ok(if mode == Mode::Background && target.is_some() {
            "pid-events"
        } else {
            "hid-events"
        })
    }
    fn held(&self) -> Vec<String> {
        self.held.borrow().names()
    }
    fn release_all(&mut self) -> Result<Vec<String>, String> {
        let ups = self.held.borrow().release_events();
        self.release_with(ups)
    }
    fn let_go(&mut self) -> Result<Vec<String>, String> {
        let ups = self.held.borrow().let_go_events();
        self.release_with(ups)
    }
}

impl FakeInput {
    fn release_with(&mut self, ups: Vec<PlannedEvent>) -> Result<Vec<String>, String> {
        let names = self.held.borrow().names();
        let mode = self.posted.borrow().last().map(|(m, _)| *m).unwrap_or(Mode::Drive);
        self.posted.borrow_mut().extend(ups.into_iter().map(|e| (mode, e)));
        self.held.borrow_mut().clear();
        self.released.borrow_mut().push(names.clone());
        Ok(names)
    }
}

#[derive(Default, Clone)]
pub struct FakeProbe {
    pub alive: Rc<RefCell<HashMap<u32, u64>>>,
}

impl ProcessProbe for FakeProbe {
    fn start_time(&self, pid: u32) -> Option<u64> {
        self.alive.borrow().get(&pid).copied()
    }
}

/// Handles to inspect the fakes after they are boxed into `Backends`.
/// Records `open` names; never starts anything.
#[derive(Default)]
pub struct FakeLauncher {
    pub opened: Rc<RefCell<Vec<(String, OpenScope)>>>,
    pub volume: Rc<RefCell<Vec<crate::lines::Volume>>>,
    pub bluetooth: Rc<RefCell<Vec<(bool, String)>>>,
    /// Set: a `bluetooth` call never finishes on its own.
    pub bluetooth_hangs: Rc<std::cell::Cell<bool>>,
    pub bluetooth_cancels: Rc<std::cell::Cell<u32>>,
    /// Set: a `volume output` switch never finishes on its own.
    pub output_hangs: Rc<std::cell::Cell<bool>>,
    pub output_cancels: Rc<std::cell::Cell<u32>>,
    pub wifi: Rc<RefCell<Vec<crate::lines::Wifi>>>,
    pub media: Rc<RefCell<Vec<crate::lines::Media>>>,
    /// What a cancelled `bluetooth` call reports (an unconfirmed undo).
    pub bluetooth_stop_note: Rc<RefCell<Option<String>>>,
    /// Devices and outputs named exactly (`exact` lines: a card's Undo).
    pub exact: Rc<RefCell<Vec<String>>>,
    /// The fake output level: `volume` changes move it; None reads unknown.
    pub level: Rc<std::cell::Cell<Option<crate::backend::VolumeLevel>>>,
}

/// A fake `bluetooth` call: done at once, or hanging until cancelled.
struct FakeRunning {
    hangs: bool,
    cancels: Rc<std::cell::Cell<u32>>,
    note: Option<String>,
}

impl crate::backend::Pending for FakeRunning {
    fn poll(&mut self) -> Option<Result<&'static str, String>> {
        (!self.hangs).then_some(Ok("launcher"))
    }

    fn cancel(&mut self) -> Option<String> {
        self.cancels.set(self.cancels.get() + 1);
        self.note.take()
    }
}

impl Launcher for FakeLauncher {
    fn supports_brave_snap(&self) -> bool {
        true
    }

    fn supports_url(&self) -> bool {
        true
    }

    fn supports_url_brave(&self) -> bool {
        true
    }

    fn supports_quit(&self) -> bool {
        true
    }

    fn supports_minimise(&self) -> bool {
        true
    }

    fn supports_url_in_app(&self) -> bool {
        true
    }

    fn open_address_in(&self, name: &str, address: &str) -> Result<&'static str, String> {
        // Recorded beside the opens, marked, so tests can tell them apart.
        self.opened
            .borrow_mut()
            .push((format!("{address} in {name}"), OpenScope::AppOnly));
        Ok("fake-url-in-app")
    }

    fn quit(&self, name: &str) -> Result<&'static str, String> {
        // Recorded beside the opens, marked, so tests can tell them apart.
        self.opened
            .borrow_mut()
            .push((format!("quit:{name}"), OpenScope::AppOnly));
        Ok("fake-quit")
    }

    fn minimise(&self, name: &str) -> Result<&'static str, String> {
        // Recorded beside the opens, marked, so tests can tell them apart.
        self.opened
            .borrow_mut()
            .push((format!("minimise:{name}"), OpenScope::AppOnly));
        Ok("fake-minimise")
    }

    fn supports_desktop_id(&self) -> bool {
        true
    }

    fn supports_app_only(&self) -> bool {
        true
    }

    fn open(&self, name: &str, scope: OpenScope) -> Result<&'static str, String> {
        self.opened.borrow_mut().push((name.to_string(), scope));
        Ok("launcher")
    }

    fn volume(&self, change: &crate::lines::Volume) -> Result<&'static str, String> {
        use crate::lines::Volume;
        self.volume.borrow_mut().push(change.clone());
        if let Some(mut l) = self.level.get() {
            match change {
                Volume::Set(n) => l.percent = (*n).into(),
                Volume::Step(n) => l.percent = (l.percent as i32 + *n as i32).clamp(0, 100) as u16,
                Volume::Mute(on) => l.muted = *on,
                Volume::Output(_) => {}
            }
            self.level.set(Some(l));
        }
        Ok("launcher")
    }

    fn volume_level(&self) -> Option<crate::backend::VolumeLevel> {
        self.level.get()
    }

    fn bluetooth(&self, connect: bool, device: &str) -> Result<Box<dyn crate::backend::Pending>, String> {
        self.bluetooth.borrow_mut().push((connect, device.to_string()));
        Ok(Box::new(FakeRunning {
            hangs: self.bluetooth_hangs.get(),
            cancels: self.bluetooth_cancels.clone(),
            note: self.bluetooth_stop_note.borrow().clone(),
        }))
    }

    fn supports_exact_devices(&self) -> bool {
        true
    }

    fn bluetooth_exact(&self, connect: bool, alias: &str) -> Result<Box<dyn crate::backend::Pending>, String> {
        self.exact.borrow_mut().push(alias.to_string());
        self.bluetooth(connect, alias)
    }

    fn audio_output_exact(&self, name: &str) -> Result<Box<dyn crate::backend::Pending>, String> {
        self.exact.borrow_mut().push(name.to_string());
        self.audio_output(name)
    }

    fn audio_output(&self, device: &str) -> Result<Box<dyn crate::backend::Pending>, String> {
        self.volume
            .borrow_mut()
            .push(crate::lines::Volume::Output(device.to_string()));
        Ok(Box::new(FakeRunning {
            hangs: self.output_hangs.get(),
            cancels: self.output_cancels.clone(),
            note: None,
        }))
    }

    fn wifi(&self, op: &crate::lines::Wifi) -> Result<Box<dyn crate::backend::Pending>, String> {
        self.wifi.borrow_mut().push(op.clone());
        Ok(Box::new(crate::backend::Done(Some(Ok("launcher")))))
    }

    fn supports_media(&self) -> bool {
        true
    }

    fn media(&self, op: &crate::lines::Media) -> Result<Box<dyn crate::backend::Pending>, String> {
        self.media.borrow_mut().push(op.clone());
        Ok(Box::new(crate::backend::Done(Some(Ok("launcher")))))
    }
}

impl FakeHandles {
    /// A fake launcher that records into `self.opened`.
    pub fn launcher(&self) -> FakeLauncher {
        FakeLauncher {
            opened: self.opened.clone(),
            volume: self.volume.clone(),
            bluetooth: self.bluetooth.clone(),
            bluetooth_hangs: self.bluetooth_hangs.clone(),
            bluetooth_cancels: self.bluetooth_cancels.clone(),
            output_hangs: self.output_hangs.clone(),
            output_cancels: self.output_cancels.clone(),
            wifi: self.wifi.clone(),
            media: self.media.clone(),
            bluetooth_stop_note: self.bluetooth_stop_note.clone(),
            level: self.level.clone(),
            exact: self.exact.clone(),
        }
    }
}

pub struct FakeHandles {
    pub grabs: Rc<RefCell<u32>>,
    pub buffered: Rc<std::cell::Cell<crate::backend::Acquired>>,
    pub tree: Rc<RefCell<Vec<AxNode>>>,
    pub acted: Rc<RefCell<Vec<(String, AxAction)>>>,
    pub ax_reads: Rc<RefCell<Vec<TargetBinding>>>,
    pub posted: Rc<RefCell<Vec<(Mode, PlannedEvent)>>>,
    pub held: Rc<RefCell<Held>>,
    pub released: Rc<RefCell<Vec<Vec<String>>>>,
    pub fail_after: Rc<RefCell<Option<usize>>>,
    pub alive: Rc<RefCell<HashMap<u32, u64>>>,
    /// Names the session asked the launcher to open, in order, with the lookup scope.
    pub opened: Rc<RefCell<Vec<(String, OpenScope)>>>,
    /// Volume changes the session asked the launcher for, in order.
    pub volume: Rc<RefCell<Vec<crate::lines::Volume>>>,
    /// Bluetooth connects (true) and disconnects, with the device named.
    pub bluetooth: Rc<RefCell<Vec<(bool, String)>>>,
    pub bluetooth_hangs: Rc<std::cell::Cell<bool>>,
    pub bluetooth_cancels: Rc<std::cell::Cell<u32>>,
    pub output_hangs: Rc<std::cell::Cell<bool>>,
    pub output_cancels: Rc<std::cell::Cell<u32>>,
    /// Wi-Fi changes the session asked the launcher for, in order.
    pub wifi: Rc<RefCell<Vec<crate::lines::Wifi>>>,
    /// Music commands the session asked the launcher for, in order.
    pub media: Rc<RefCell<Vec<crate::lines::Media>>>,
    /// What a cancelled `bluetooth` call reports (an unconfirmed undo).
    pub bluetooth_stop_note: Rc<RefCell<Option<String>>>,
    /// Devices and outputs a line named exactly, in order.
    pub exact: Rc<RefCell<Vec<String>>>,
    /// The fake output level (see `FakeLauncher::level`).
    pub level: Rc<std::cell::Cell<Option<crate::backend::VolumeLevel>>>,
}

/// Fake backends. `target` makes the fake capture report frames from that
/// app instance and lists one window for it; it is also alive in the probe.
pub fn backends(target: Option<TargetBinding>) -> (Backends, FakeHandles) {
    let mut capture = FakeCapture::new();
    let probe = FakeProbe::default();
    if let Some(t) = target {
        capture.owner = Some(t);
        capture.windows.push(WindowInfo {
            owner: t,
            rect: [100.0, 100.0, 800.0, 500.0],
            on_screen: true,
        });
        probe.alive.borrow_mut().insert(t.pid, t.start_time);
    }
    let ax = FakeAccessibility::default();
    let input = FakeInput::default();
    let handles = FakeHandles {
        opened: Default::default(),
        volume: Default::default(),
        bluetooth: Default::default(),
        bluetooth_hangs: Default::default(),
        bluetooth_cancels: Default::default(),
        output_hangs: Default::default(),
        output_cancels: Default::default(),
        wifi: Default::default(),
        media: Default::default(),
        bluetooth_stop_note: Default::default(),
        exact: Default::default(),
        level: Default::default(),
        grabs: capture.grabs.clone(),
        buffered: capture.buffered.clone(),
        tree: ax.tree.clone(),
        acted: ax.acted.clone(),
        ax_reads: ax.reads.clone(),
        posted: input.posted.clone(),
        held: input.held.clone(),
        released: input.released.clone(),
        fail_after: input.fail_after.clone(),
        alive: probe.alive.clone(),
    };
    (
        Backends {
            capture: Box::new(capture),
            ax: Box::new(ax),
            input: Box::new(input),
            probe: Box::new(probe),
        },
        handles,
    )
}
