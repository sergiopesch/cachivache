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
    /// `spa_meta_header.pts`, if the buffer has a header.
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
    // The chunk and header carry independent flags. An empty or bad
    // chunk can still point at recycled storage with a recent header.
    // Never publish those bytes under that timestamp.
    if chunk.flags as u32 & (sys::SPA_CHUNK_FLAG_EMPTY | sys::SPA_CHUNK_FLAG_CORRUPTED) != 0 {
        return None;
    }
    let mut pts = None;
    if !b.metas.is_null() {
        let metas = unsafe { std::slice::from_raw_parts(b.metas, b.n_metas as usize) };
        for m in metas {
            if m.type_ == sys::SPA_META_Header
                && !m.data.is_null()
                && m.size as usize >= std::mem::size_of::<sys::spa_meta_header>()
            {
                let header = unsafe { &*(m.data as *const sys::spa_meta_header) };
                // A gap, codec header or dependent frame is not a full RGB picture.
                let invalid = sys::SPA_META_HEADER_FLAG_CORRUPTED
                    | sys::SPA_META_HEADER_FLAG_GAP
                    | sys::SPA_META_HEADER_FLAG_HEADER
                    | sys::SPA_META_HEADER_FLAG_DELTA_UNIT;
                if header.flags & invalid != 0 {
                    return None;
                }
                pts = Some(header.pts);
            }
        }
    }
    let bytes = unsafe { std::slice::from_raw_parts(d.data as *const u8, d.maxsize as usize) };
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
    streaming: bool,
    latest: Latest,
    layout: Option<(PixelFormat, [u32; 2])>,
}

impl Negotiated {
    fn clear_picture(&self) {
        if let Ok(mut latest) = self.latest.lock() {
            *latest = None;
        }
    }

    fn format_changed(&mut self, param: Option<&Pod>) {
        // A format can be withdrawn independently of a state change.
        // Never interpret the next buffer with a previous source's layout.
        let next = param.and_then(|pod| {
            let mut info = spa::param::video::VideoInfoRaw::default();
            info.parse(pod).ok()?;
            let size = info.size();
            Some((layout(info.format())?, [size.width, size.height]))
        });
        if self.layout != next {
            self.clear_picture();
            self.layout = next;
        }
    }

    fn state_changed(&mut self, state: pw::stream::StreamState) {
        self.streaming = state == pw::stream::StreamState::Streaming;
        if !self.streaming {
            // A disconnected or paused source can stop sending buffers
            // indefinitely. Do not serve its last picture during a gap.
            self.clear_picture();
        }
    }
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
                        streaming: false,
                        latest: shared,
                        layout: None,
                    })
                    .state_changed(|_, n, _, state| n.state_changed(state))
                    .param_changed(|stream, n, id, param| {
                        if id != spa::param::ParamType::Format.as_raw() {
                            return;
                        }
                        n.format_changed(param);
                        if n.layout.is_none() {
                            return;
                        }
                        // Ask for each buffer's header: its pts says when the
                        // compositor produced the pixels (freshness proof).
                        if let Some(meta) = header_meta_param() {
                            if let Some(pod) = Pod::from_bytes(&meta) {
                                let _ = stream.update_params(&mut [pod]);
                            }
                        }
                    })
                    .process(|stream, n| {
                        // The buffer's pts is mapped onto `Instant` through
                        // this pair. `Instant` first: a delay between the two
                        // reads makes the buffer look older, never newer.
                        let now = std::time::Instant::now();
                        let now_ns = portal::monotonic_ns();
                        // SAFETY: a buffer dequeued from this stream, queued
                        // back by the guard when this callback returns.
                        let raw = unsafe { stream.dequeue_raw_buffer() };
                        let Some(held) = Held::new(stream, raw) else { return };
                        // Return a late buffer even if the source has just
                        // paused. It must not refill the cleared cache.
                        let (true, Some((format, [w, h]))) = (n.streaming, n.layout) else {
                            return;
                        };
                        // SAFETY: `held` keeps the buffer dequeued (ours) for this scope.
                        let Some(view) = (unsafe { view(held.raw) }) else {
                            return;
                        };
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
                        if let Ok(mut l) = n.latest.lock() {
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

#[cfg(test)]
mod tests {
    use super::*;
    use spa::sys;
    use std::time::{Duration, Instant};

    fn picture() -> RawFrame {
        RawFrame {
            width: 1,
            height: 1,
            stride: 4,
            format: PixelFormat::BGRX,
            data: vec![0; 4],
            produced: Some(Instant::now()),
        }
    }

    #[test]
    fn losing_the_format_invalidates_the_picture_and_layout() {
        let metadata = header_meta_param().unwrap();
        for param in [None, Some(Pod::from_bytes(&metadata).unwrap())] {
            let latest = Arc::new(Mutex::new(Some(picture())));
            let mut source = Negotiated {
                streaming: true,
                latest: latest.clone(),
                layout: Some((PixelFormat::BGRX, [1, 1])),
            };
            source.format_changed(param);
            assert!(latest.lock().unwrap().is_none());
            assert_eq!(source.layout, None);
        }
    }

    #[test]
    fn resuming_requires_a_new_picture() {
        use pw::stream::StreamState;
        let latest = Arc::new(Mutex::new(None));
        let mut source = Negotiated {
            streaming: false,
            latest: latest.clone(),
            layout: Some((PixelFormat::BGRX, [1, 1])),
        };
        for state in [
            StreamState::Paused,
            StreamState::Unconnected,
            StreamState::Connecting,
            StreamState::Error("source lost".into()),
        ] {
            source.state_changed(StreamState::Streaming);
            assert!(source.streaming);
            *latest.lock().unwrap() = Some(picture());
            source.state_changed(state);
            assert!(!source.streaming);
            assert!(latest.lock().unwrap().is_none());
            source.state_changed(StreamState::Streaming);
            assert!(latest.lock().unwrap().is_none());
        }
    }

    // One recycled pixel. A nonzero size and a recent timestamp alone
    // don't establish that the producer wrote a new picture.
    fn queued(chunk_flags: u32, header_flags: u32, pts: i64) -> Option<i64> {
        let mut pixel = [24_u8, 51, 69, 255];
        let mut chunk = sys::spa_chunk {
            offset: 0,
            size: 4,
            stride: 4,
            flags: chunk_flags as i32,
        };
        let mut data = sys::spa_data {
            type_: sys::SPA_DATA_MemPtr,
            flags: sys::SPA_DATA_FLAG_READABLE,
            fd: -1,
            mapoffset: 0,
            maxsize: 4,
            data: pixel.as_mut_ptr().cast(),
            chunk: &mut chunk,
        };
        let mut header = sys::spa_meta_header {
            flags: header_flags,
            offset: 0,
            pts,
            dts_offset: 0,
            seq: 1,
        };
        let mut meta = sys::spa_meta {
            type_: sys::SPA_META_Header,
            size: std::mem::size_of_val(&header) as u32,
            data: (&raw mut header).cast(),
        };
        let mut buffer = sys::spa_buffer {
            n_metas: 1,
            n_datas: 1,
            metas: &mut meta,
            datas: &mut data,
        };
        // SAFETY: pw_buffer contains only integers and raw pointers. Its
        // trailing fields vary by PipeWire version and are unused here.
        let mut raw: pw::sys::pw_buffer = unsafe { std::mem::zeroed() };
        raw.buffer = &mut buffer;
        // SAFETY: all pointed-to values above live through this read.
        unsafe { view(&mut raw) }.map(|v| v.pts.expect("fixture header present"))
    }

    #[test]
    fn a_queued_picture_keeps_its_pre_mask_time() {
        let now = Instant::now();
        let mask = now - Duration::from_millis(20);
        let produced = |pts| queued(0, 0, pts).and_then(|t| portal::produced_at(t, 100_000_000, now));
        assert!(produced(70_000_000).unwrap() < mask);
        assert!(produced(90_000_000).unwrap() > mask);
        assert_eq!(produced(0), None);
    }

    #[test]
    fn a_new_timestamp_cannot_make_recycled_pixels_fresh() {
        for flags in [sys::SPA_CHUNK_FLAG_EMPTY, sys::SPA_CHUNK_FLAG_CORRUPTED] {
            assert_eq!(queued(flags, 0, 90_000_000), None, "chunk flags {flags}");
        }
        for flags in [
            sys::SPA_META_HEADER_FLAG_GAP,
            sys::SPA_META_HEADER_FLAG_CORRUPTED,
            sys::SPA_META_HEADER_FLAG_HEADER,
            sys::SPA_META_HEADER_FLAG_DELTA_UNIT,
        ] {
            assert_eq!(queued(0, flags, 90_000_000), None, "header flags {flags}");
        }
        assert_eq!(
            queued(0, sys::SPA_META_HEADER_FLAG_DISCONT, 90_000_000),
            Some(90_000_000)
        );
    }
}
