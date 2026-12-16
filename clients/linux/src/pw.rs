//! Frames of a portal ScreenCast stream from PipeWire (Linux, `pipewire`
//! feature). The PipeWire loop runs on its own thread and keeps the newest
//! frame; capture takes a copy when it needs one.
//!
//! Only shared-memory buffers in 32-bit RGB layouts are asked for (no DMA-BUF
//! modifiers), so the compositor falls back to buffers the CPU can read.
//!
//! Never run on real Linux by its author; it needs libpipewire-0.3 and clang
//! to build, so it is compiled only where those exist (the Linux CI job).

use std::sync::{Arc, Mutex};

use pipewire as pw;
use pw::properties::properties;
use pw::spa;
use pw::spa::param::video::VideoFormat;
use pw::spa::pod::Pod;

use crate::pixels::PixelFormat;
use crate::portal;
use crate::portal_dbus::{FrameSource, RawFrame};

type Latest = Arc<Mutex<Option<RawFrame>>>;

pub struct PipeWireFrames {
    latest: Latest,
    stop: pw::channel::Sender<()>,
}

impl FrameSource for PipeWireFrames {
    fn latest(&self) -> Option<RawFrame> {
        self.latest.lock().ok()?.clone()
    }
}

impl Drop for PipeWireFrames {
    fn drop(&mut self) {
        let _ = self.stop.send(());
    }
}

fn layout(f: VideoFormat) -> Option<PixelFormat> {
    // Little-endian 32-bit words: BGRx bytes are B, G, R, x.
    match f {
        VideoFormat::BGRx | VideoFormat::BGRA => Some(PixelFormat::BGRX),
        VideoFormat::RGBx | VideoFormat::RGBA => Some(PixelFormat::RGBX),
        _ => None,
    }
}

/// A buffer dequeued from the stream, queued back when dropped.
struct Held<'s> {
    stream: &'s pw::stream::Stream,
    raw: *mut pw::sys::pw_buffer,
}

impl<'s> Held<'s> {
    fn new(stream: &'s pw::stream::Stream, raw: *mut pw::sys::pw_buffer) -> Option<Self> {
        (!raw.is_null()).then_some(Held { stream, raw })
    }
}

impl Drop for Held<'_> {
    fn drop(&mut self) {
        // SAFETY: dequeued from this stream by `Held::new`'s caller, queued once.
        unsafe { self.stream.queue_raw_buffer(self.raw) };
    }
}

/// The first data plane of a buffer and its header pts, if it has one.
struct View<'a> {
    bytes: &'a [u8],
    offset: usize,
    size: usize,
    stride: i32,
    /// `spa_meta_header.pts`, unless the header is missing or the buffer is
    /// marked corrupted.
    pts: Option<i64>,
}

/// # Safety
/// `raw` is a non-null buffer dequeued from a stream and not yet queued back;
/// the view must not outlive that.
unsafe fn view<'a>(raw: *mut pw::sys::pw_buffer) -> Option<View<'a>> {
    use spa::sys;
    let buffer = unsafe { (*raw).buffer };
    if buffer.is_null() {
        return None;
    }
    let b = unsafe { &*buffer };
    if b.n_datas == 0 || b.datas.is_null() {
        return None;
    }
    let d = unsafe { &*b.datas };
    if d.data.is_null() || d.chunk.is_null() {
        return None;
    }
    let chunk = unsafe { &*d.chunk };
    let bytes = unsafe { std::slice::from_raw_parts(d.data as *const u8, d.maxsize as usize) };
    let mut pts = None;
    if !b.metas.is_null() {
        let metas = unsafe { std::slice::from_raw_parts(b.metas, b.n_metas as usize) };
        for m in metas {
            if m.type_ == sys::SPA_META_Header
                && !m.data.is_null()
                && m.size as usize >= std::mem::size_of::<sys::spa_meta_header>()
            {
                let header = unsafe { &*(m.data as *const sys::spa_meta_header) };
                if header.flags & sys::SPA_META_HEADER_FLAG_CORRUPTED == 0 {
                    pts = Some(header.pts);
                }
            }
        }
    }
    Some(View {
        bytes,
        offset: chunk.offset as usize,
        size: chunk.size as usize,
        stride: chunk.stride,
        pts,
    })
}

/// SPA_PARAM_Meta asking for a `spa_meta_header` on every buffer.
fn header_meta_param() -> Option<Vec<u8>> {
    use spa::pod::{Object, Property, Value};
    use spa::sys;
    let obj = Object {
        type_: sys::SPA_TYPE_OBJECT_ParamMeta,
        id: sys::SPA_PARAM_Meta,
        properties: vec![
            Property::new(
                sys::SPA_PARAM_META_type,
                Value::Id(spa::utils::Id(sys::SPA_META_Header)),
            ),
            Property::new(
                sys::SPA_PARAM_META_size,
                Value::Int(std::mem::size_of::<sys::spa_meta_header>() as i32),
            ),
        ],
    };
    spa::pod::serialize::PodSerializer::serialize(std::io::Cursor::new(Vec::new()), &Value::Object(obj))
        .ok()
        .map(|v| v.0.into_inner())
}

struct Negotiated {
    format: Option<PixelFormat>,
    size: [u32; 2],
}

impl PipeWireFrames {
    pub fn start(fd: zbus::zvariant::OwnedFd, node: u32) -> Result<PipeWireFrames, String> {
        let fd: std::os::fd::OwnedFd = fd.into();
        let latest: Latest = Arc::new(Mutex::new(None));
        let (stop, stop_rx) = pw::channel::channel::<()>();
        let (ready_tx, ready_rx) = std::sync::mpsc::channel::<Result<(), String>>();
        let shared = latest.clone();
        std::thread::Builder::new()
            .name("freefall-pipewire".into())
            .spawn(move || {
                let fail = |tx: &std::sync::mpsc::Sender<Result<(), String>>, e: pw::Error| {
                    let _ = tx.send(Err(format!("pipewire: {e}")));
                };
                pw::init();
                let mainloop = match pw::main_loop::MainLoopRc::new(None) {
                    Ok(m) => m,
                    Err(e) => return fail(&ready_tx, e),
                };
                let context = match pw::context::ContextRc::new(&mainloop, None) {
                    Ok(c) => c,
                    Err(e) => return fail(&ready_tx, e),
                };
                let core = match context.connect_fd_rc(fd, None) {
                    Ok(c) => c,
                    Err(e) => return fail(&ready_tx, e),
                };
                let stream = match pw::stream::StreamBox::new(
                    &core,
                    "freefall-capture",
                    properties! {
                        *pw::keys::MEDIA_TYPE => "Video",
                        *pw::keys::MEDIA_CATEGORY => "Capture",
                        *pw::keys::MEDIA_ROLE => "Screen",
                    },
                ) {
                    Ok(s) => s,
                    Err(e) => return fail(&ready_tx, e),
                };
                let listener = stream
                    .add_local_listener_with_user_data(Negotiated {
                        format: None,
                        size: [0, 0],
                    })
                    .param_changed(|stream, n, id, param| {
                        let Some(param) = param else { return };
                        if id != spa::param::ParamType::Format.as_raw() {
                            return;
                        }
                        let mut info = spa::param::video::VideoInfoRaw::default();
                        if info.parse(param).is_ok() {
                            n.format = layout(info.format());
                            n.size = [info.size().width, info.size().height];
                        }
                        // Ask for each buffer's header: its pts says when the
                        // compositor produced the pixels (freshness proof).
                        if let Some(meta) = header_meta_param() {
                            if let Some(pod) = Pod::from_bytes(&meta) {
                                let _ = stream.update_params(&mut [pod]);
                            }
                        }
                    })
                    .process(move |stream, n| {
                        let Some(format) = n.format else { return };
                        // The buffer's pts is mapped onto `Instant` through
                        // this pair. `Instant` first: a delay between the two
                        // reads makes the buffer look older, never newer.
                        let now = std::time::Instant::now();
                        let now_ns = portal::monotonic_ns();
                        // SAFETY: a buffer dequeued from this stream, queued
                        // back by the guard when this callback returns.
                        let raw = unsafe { stream.dequeue_raw_buffer() };
                        let Some(held) = Held::new(stream, raw) else { return };
                        // SAFETY: `held` keeps the buffer dequeued (ours) for this scope.
                        let Some(view) = (unsafe { view(held.raw) }) else {
                            return;
                        };
                        let [w, h] = n.size;
                        let (offset, size, stride) = (view.offset, view.size, view.stride);
                        let stride = if stride > 0 { stride as usize } else { w as usize * 4 };
                        let bytes = view.bytes;
                        let end = offset.saturating_add(size).min(bytes.len());
                        if w == 0
                            || h == 0
                            || end <= offset
                            || end - offset < stride * (h as usize - 1) + w as usize * 4
                        {
                            return;
                        }
                        // The compositor's own production time. Without a
                        // trustworthy one the frame's age is unknown: never
                        // the time it was dequeued or copied, which can come
                        // long after its pixels (a queued or slow buffer).
                        let produced = view.pts.and_then(|pts| portal::produced_at(pts, now_ns, now));
                        let frame = RawFrame {
                            width: w,
                            height: h,
                            stride,
                            format,
                            data: bytes[offset..end].to_vec(),
                            produced,
                        };
                        drop(held);
                        if let Ok(mut l) = shared.lock() {
                            *l = Some(frame);
                        }
                    })
                    .register();
                let _listener = match listener {
                    Ok(l) => l,
                    Err(e) => return fail(&ready_tx, e),
                };
                let obj = spa::pod::object!(
                    spa::utils::SpaTypes::ObjectParamFormat,
                    spa::param::ParamType::EnumFormat,
                    spa::pod::property!(
                        spa::param::format::FormatProperties::MediaType,
                        Id,
                        spa::param::format::MediaType::Video
                    ),
                    spa::pod::property!(
                        spa::param::format::FormatProperties::MediaSubtype,
                        Id,
                        spa::param::format::MediaSubtype::Raw
                    ),
                    spa::pod::property!(
                        spa::param::format::FormatProperties::VideoFormat,
                        Choice,
                        Enum,
                        Id,
                        VideoFormat::BGRx,
                        VideoFormat::BGRx,
                        VideoFormat::BGRA,
                        VideoFormat::RGBx,
                        VideoFormat::RGBA
                    ),
                    spa::pod::property!(
                        spa::param::format::FormatProperties::VideoSize,
                        Choice,
                        Range,
                        Rectangle,
                        spa::utils::Rectangle {
                            width: 1920,
                            height: 1080
                        },
                        spa::utils::Rectangle { width: 1, height: 1 },
                        spa::utils::Rectangle {
                            width: 8192,
                            height: 8192
                        }
                    ),
                    spa::pod::property!(
                        spa::param::format::FormatProperties::VideoFramerate,
                        Choice,
                        Range,
                        Fraction,
                        spa::utils::Fraction { num: 5, denom: 1 },
                        spa::utils::Fraction { num: 0, denom: 1 },
                        spa::utils::Fraction { num: 30, denom: 1 }
                    ),
                );
                let values: Vec<u8> = match spa::pod::serialize::PodSerializer::serialize(
                    std::io::Cursor::new(Vec::new()),
                    &spa::pod::Value::Object(obj),
                ) {
                    Ok(v) => v.0.into_inner(),
                    Err(_) => {
                        let _ = ready_tx.send(Err("pipewire: format pod".into()));
                        return;
                    }
                };
                let Some(pod) = Pod::from_bytes(&values) else {
                    let _ = ready_tx.send(Err("pipewire: format pod".into()));
                    return;
                };
                let mut params = [pod];
                if let Err(e) = stream.connect(
                    spa::utils::Direction::Input,
                    Some(node),
                    pw::stream::StreamFlags::AUTOCONNECT | pw::stream::StreamFlags::MAP_BUFFERS,
                    &mut params,
                ) {
                    return fail(&ready_tx, e);
                }
                let quit = mainloop.clone();
                let _stop = stop_rx.attach(mainloop.loop_(), move |_| quit.quit());
                let _ = ready_tx.send(Ok(()));
                mainloop.run();
            })
            .map_err(|e| format!("pipewire thread: {e}"))?;
        ready_rx.recv().map_err(|_| "pipewire thread ended".to_string())??;
        Ok(PipeWireFrames { latest, stop })
    }
}
