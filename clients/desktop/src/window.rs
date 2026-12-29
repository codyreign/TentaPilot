//! The voice worker owns this ABI. Only the verified foreground window
//! is eligible. Never enumerate the desktop, post in the background or
//! accept a model-supplied process, HWND, URL, program or key sequence.
use freefall_client_core::{
    backend::Input,
    lines::Button,
    plan::{Mapping, PlannedEvent as Event},
    privacy::TargetBinding,
    protocol::Mode,
};
use freefall_windows::win::{capture, input::WinInput, probe};
use serde::Deserialize;
use std::{
    cell::Cell,
    sync::atomic::{AtomicU64, Ordering},
    time::{Duration, Instant},
};
use windows::Win32::System::Variant::VARIANT;
use windows::Win32::UI::Accessibility::{
    IUIAutomationTextPattern, TreeScope_Descendants, UIA_NamePropertyId, UIA_TextPatternId,
};
use windows::Win32::{
    Foundation::{POINT, RECT},
    Graphics::Dwm::{DWMWA_EXTENDED_FRAME_BOUNDS, DwmGetWindowAttribute},
    System::Com::{CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED, CoCreateInstance, CoInitializeEx},
    UI::{
        Accessibility::{
            CUIAutomation, IUIAutomation, IUIAutomationElement, IUIAutomationValuePattern, UIA_CustomControlTypeId,
            UIA_DocumentControlTypeId, UIA_EditControlTypeId, UIA_ImageControlTypeId, UIA_PaneControlTypeId, UIA_ValuePatternId, UIA_WindowControlTypeId,
        },
        HiDpi::{DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, SetThreadDpiAwarenessContext},
        Input::KeyboardAndMouse::GetAsyncKeyState,
        WindowsAndMessaging::{
            GA_ROOT, GetAncestor, GetClassNameW, GetCursorPos, GetForegroundWindow, IsIconic, IsWindowVisible, WindowFromPoint,
        },
    },
};
#[path = "controls.rs"]
mod controls;

static REVOKED: AtomicU64 = AtomicU64::new(0);
thread_local! { static READY: Cell<bool> = const { Cell::new(false) }; }

fn init() -> bool {
    READY.with(|r| {
        if !r.get() {
            // SAFETY: worker threads run in the MTA and use physical coordinates.
            unsafe {
                if SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
                    .0
                    .is_null()
                    || CoInitializeEx(None, COINIT_MULTITHREADED).is_err()
                {
                    return false;
                }
            }
            r.set(true);
        }
        true
    })
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct Selection {
    hwnd: isize,
    pid: u32,
    started: u64,
    epoch: u64,
    rect: [i32; 4],
    pixels: [u32; 2],
}
// Mirror the shell's hosted-window identity check. Windows may return
// the hosted CoreWindow as foreground after the frame has been activated.
// A sibling, owned popup or unrelated window is never equivalent.
fn foreground_matches(frame: windows::Win32::Foundation::HWND) -> bool {
    fn class_is(h: windows::Win32::Foundation::HWND, name: &str) -> bool {
        let mut buf = [0u16; 64];
        let len = unsafe { GetClassNameW(h, &mut buf) } as usize;
        len != 0 && buf[..len].iter().copied().eq(name.encode_utf16())
    }
    // SAFETY: read-only queries on window handles returned by Windows.
    unsafe {
        let active = GetForegroundWindow();
        active == frame
            || (!active.0.is_null()
                && IsWindowVisible(active).as_bool()
                && GetAncestor(active, GA_ROOT) == frame
                && class_is(active, "Windows.UI.Core.CoreWindow")
                && class_is(frame, "ApplicationFrameWindow"))
    }
}
impl Selection {
    fn bounds(&self) -> Option<[i32; 4]> {
        let h = probe::hwnd(self.hwnd);
        let mut r = RECT::default();
        // SAFETY: only handle/geometry queries. No memory from other processes.
        unsafe {
            if self.epoch == 0
                || self.epoch <= REVOKED.load(Ordering::SeqCst)
                || h.0.is_null()
                || !foreground_matches(h)
                || !IsWindowVisible(h).as_bool()
                || IsIconic(h).as_bool()
                || GetAsyncKeyState(0x1b) < 0
                || probe::pid_of(h) != self.pid
                || probe::start_time(self.pid) != Some(self.started)
            {
                return None;
            }
            DwmGetWindowAttribute(
                h,
                DWMWA_EXTENDED_FRAME_BOUNDS,
                (&mut r as *mut RECT).cast(),
                size_of::<RECT>() as u32,
            )
            .ok()?;
        }
        let w = r.right.checked_sub(r.left)?;
        let h = r.bottom.checked_sub(r.top)?;
        if !(64..=16384).contains(&w) || !(48..=16384).contains(&h) {
            return None;
        }
        Some([r.left, r.top, w, h])
    }
    fn current(&self) -> bool {
        self.bounds() == Some(self.rect)
    }
    fn address(&self, x: i64, y: i64) -> Option<(f64, f64)> {
        let m = Mapping {
            region: self.rect.map(f64::from),
            frame: self.pixels,
        };
        let (x, y) = m.to_global(x, y).ok()?;
        // A floating window or another top-level window of the same PID
        // must never receive a click intended for this image.
        let point = POINT {
            x: x.floor() as i32,
            y: y.floor() as i32,
        };
        let hit = unsafe { GetAncestor(WindowFromPoint(point), GA_ROOT) };
        (hit == probe::hwnd(self.hwnd)).then_some((x, y))
    }
    fn post(&self, events: &[Event]) -> Option<()> {
        if !self.current() {
            return None;
        }
        let mut input = WinInput::default();
        let binding = TargetBinding {
            pid: self.pid,
            start_time: self.started,
        };
        let ok = input.post(events, Mode::Drive, Some(binding)).is_ok();
        input.release_all().ok()?;
        ok.then_some(())
    }
}

// Fail closed on unknown accessibility state. Never read field values.
fn inspect(element: &IUIAutomationElement, editing: bool, clicking: bool) -> Option<()> {
    unsafe {
        if element.CurrentIsPassword().ok()?.as_bool() {
            return None;
        }
        if !editing && !clicking {
            return Some(());
        }
        let kind = element.CurrentControlType().ok()?;
        if editing && kind != UIA_EditControlTypeId && kind != UIA_DocumentControlTypeId {
            if kind != UIA_CustomControlTypeId
                || !element.CurrentIsKeyboardFocusable().ok()?.as_bool()
                || element.CurrentIsOffscreen().ok()?.as_bool()
                || !element.CurrentIsEnabled().ok()?.as_bool()
            {
                return None;
            }
            element
                .GetCurrentPatternAs::<IUIAutomationTextPattern>(UIA_TextPatternId)
                .ok()?;
            let p = element
                .GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                .ok()?;
            if p.CurrentIsReadOnly().ok()?.as_bool() {
                return None;
            }
        }
        let name = element.CurrentName().ok()?.to_string().to_lowercase();
        permitted_surface(&name).then_some(())
    }
}

// Cache-only discovery and direct hit testing must agree about protected
// surfaces. Both callers normalize the accessible name to lowercase.
fn permitted_surface(name: &str) -> bool {
    let deny = [
        "password",
        "passcode",
        "verification code",
        "api key",
        "address and search",
        "address bar",
        "card number",
        "security code",
        "one-time",
        "credit card",
        "terminal",
        "payment",
        "sign in",
        "delete",
        "purchase",
        "check out",
        "buy now",
        "place order",
        "submit",
        "publish",
        "install",
        "send",
    ];
    !deny.iter().any(|s| name.contains(s))
}
fn automation() -> Option<IUIAutomation> {
    unsafe { CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER).ok() }
}
fn focus(a: &IUIAutomation, editing: bool) -> Option<()> {
    let e = unsafe { a.GetFocusedElement() }.ok()?;
    inspect(&e, editing, false)
}

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
enum Step {
    SetRange { text: String, percent: f64 },
    SetValue { text: String, value: f64 },
    SetToggle { text: String, state: String },
    Choose { text: String },
    Expand { text: String },
    Collapse { text: String },
    Invoke { text: String },
    Move { x: i64, y: i64 },
    Drag { x: i64, y: i64, end_x: i64, end_y: i64 },
    Click { x: i64, y: i64 },
    RightClick { x: i64, y: i64 },
    DoubleClick { x: i64, y: i64 },
    Scroll { x: i64, y: i64, lines: i64 },
    Type {
        text: String,
        anchor: Option<[i64; 2]>,
        #[serde(default)]
        word_extent: Option<usize>,
    },
    ClickLabel { text: String },
    SelectText { text: String },
    Key { key: String, anchor: Option<[i64; 2]> },
}
fn canvas_key(key: &str, anchored: bool) -> Option<Vec<Event>> {
    // The input backend uses the macOS spelling "delete" for Backspace.
    let code = match key {
        "escape" => "escape",
        "delete" if anchored => "forwarddelete",
        _ => return None,
    };
    Some(vec![Event::KeyDown { key: code.into() }, Event::KeyUp { key: code.into() }])
}

fn chord(key: &str) -> Option<Vec<Event>> {
    match key {
        "left" | "right" | "up" | "down" | "home" | "end" | "ctrl+a" | "ctrl+z" | "ctrl+y" | "ctrl+b" | "ctrl+i"
        | "ctrl+u" | "shift+home" | "shift+end" | "shift+left" | "shift+right" | "shift+up" | "shift+down"
        | "ctrl+left" | "ctrl+right" | "ctrl+home" | "ctrl+end" | "ctrl+shift+left" | "ctrl+shift+right"
        | "ctrl+shift+home" | "ctrl+shift+end" => {}
        _ => return None,
    }
    let mut events = Vec::new();
    for k in key.split('+') {
        events.push(Event::KeyDown { key: k.into() });
    }
    for k in key.split('+').rev() {
        events.push(Event::KeyUp { key: k.into() });
    }
    Some(events)
}
// Only use a unique visible label. Never return an accessibility tree or
// field contents to the model. Resolve the hit again through the pointer path.
fn label_point(s: &Selection, a: &IUIAutomation, text: &str) -> Option<(i64, i64)> {
    if text.trim().is_empty() || text.len() > 512 {
        return None;
    }
    unsafe {
        let root = a.ElementFromHandle(probe::hwnd(s.hwnd)).ok()?;
        let filter = a
            .CreatePropertyCondition(UIA_NamePropertyId, &VARIANT::from(text))
            .ok()?;
        let list = root.FindAll(TreeScope_Descendants, &filter).ok()?;
        let count = list.Length().ok()?;
        if !(1..=12).contains(&count) {
            return None;
        }
        let mut result = None;
        for index in 0..count {
            let item = list.GetElement(index).ok()?;
            if item.CurrentIsOffscreen().ok()?.as_bool() || !item.CurrentIsEnabled().ok()?.as_bool() {
                continue;
            }
            inspect(&item, false, true)?;
            let r = item.CurrentBoundingRectangle().ok()?;
            if r.right <= r.left || r.bottom <= r.top {
                continue;
            }
            let [left, top, w, h] = s.rect;
            let x = ((i64::from(r.left) + i64::from(r.right)) / 2 - i64::from(left)) * i64::from(s.pixels[0])
                / i64::from(w);
            let y =
                ((i64::from(r.top) + i64::from(r.bottom)) / 2 - i64::from(top)) * i64::from(s.pixels[1]) / i64::from(h);
            if s.address(x, y).is_some() {
                if let Some((px, py)) = result {
                    if i64::abs(px - x) > 4 || i64::abs(py - y) > 4 {
                        return None;
                    }
                }
                result = Some((x, y));
            }
        }
        result
    }
}

fn cursor() -> Option<(f64, f64)> {
    let mut p = POINT::default();
    unsafe { GetCursorPos(&mut p) }.ok()?;
    Some((p.x as f64, p.y as f64))
}

fn free_pointer() -> bool {
    unsafe { [1, 2, 4].iter().all(|&k| GetAsyncKeyState(k) >= 0) }
}

fn on_path(previous: (f64, f64)) -> Option<()> {
    let (x, y) = cursor()?;
    ((previous.0.floor() - x).abs() <= 1. && (previous.1.floor() - y).abs() <= 1.).then_some(())
}

fn travel_ms(distance: f64) -> u64 {
    if distance < 36. {
        0
    } else {
        (18. + 1.25 * distance.sqrt()).min(62.) as u64
    }
}

// Schedule by elapsed time. Skip late samples instead of extending each
// movement when a frame is slow. No global changes to timer resolution.
fn motion(ms: u64, mut sample: impl FnMut(f64) -> Option<()>) -> Option<()> {
    if ms == 0 {
        return Some(());
    }
    let start = Instant::now();
    let budget = Duration::from_millis(ms);
    loop {
        std::thread::sleep(Duration::from_millis(6).min(budget.saturating_sub(start.elapsed())));
        let t = start.elapsed().as_secs_f64() / budget.as_secs_f64();
        if t >= 1. {
            return Some(());
        }
        sample(t * t * (3. - 2. * t))?;
    }
}

// A small arc for free travel only. A held drag stays exactly on its line.
// The last move is always batched with the requested click or scroll.
fn approach(s: &Selection, end: (f64, f64)) -> Option<()> {
    if !free_pointer() {
        return None;
    }
    let start = cursor()?;
    let (dx, dy) = (end.0 - start.0, end.1 - start.1);
    let distance = dx.hypot(dy);
    let ms = travel_ms(distance);
    if ms == 0 {
        return Some(());
    }
    let mut previous = start;
    let bend = (0.025 * distance).min(12.) / distance;
    motion(ms, |u| {
        if !s.current() || !free_pointer() {
            return None;
        }
        on_path(previous)?;
        let k = 4. * u * (1. - u) * bend;
        let x = start.0 + dx * u - dy * k;
        let y = start.1 + dy * u + dx * k;
        let p = POINT {
            x: x.floor() as i32,
            y: y.floor() as i32,
        };
        // Don't hover over an unrelated window on the way in.
        if unsafe { GetAncestor(WindowFromPoint(p), GA_ROOT) } == probe::hwnd(s.hwnd) {
            s.post(&[Event::MouseMove { x, y }])?;
            previous = (x, y);
        }
        Some(())
    })?;
    on_path(previous)?;
    (s.current() && free_pointer()).then_some(())
}

fn drag(s: &Selection, a: &IUIAutomation, x: i64, y: i64, end_x: i64, end_y: i64) -> Option<()> {
    if (x, y) == (end_x, end_y) || unsafe { GetAsyncKeyState(1) < 0 || GetAsyncKeyState(2) < 0 } {
        return None;
    }
    let start = s.address(x, y)?;
    let end = s.address(end_x, end_y)?;
    for (px, py) in [start, end] {
        let item = unsafe {
            a.ElementFromPoint(POINT {
                x: px.floor() as i32,
                y: py.floor() as i32,
            })
        }
        .ok()?;
        inspect(&item, false, true)?;
    }
    let distance = (end.0 - start.0).hypot(end.1 - start.1);
    let count = ((distance / 10.).ceil() as i64).clamp(12, 256);
    let point = |u: f64| {
        s.address(
            x + ((end_x - x) as f64 * u).round() as i64,
            y + ((end_y - y) as f64 * u).round() as i64,
        )
    };
    // Reject a crossing of another top-level window before grabbing anything.
    for i in 0..=count {
        point(i as f64 / count as f64)?;
    }
    approach(s, start)?;
    point(0.)?;
    point(1.)?;
    inspect(
        &unsafe {
            a.ElementFromPoint(POINT {
                x: start.0.floor() as i32,
                y: start.1.floor() as i32,
            })
        }
        .ok()?,
        false,
        true,
    )?;
    let mut input = WinInput::default();
    let binding = Some(TargetBinding {
        pid: s.pid,
        start_time: s.started,
    });
    let result = (|| {
        if !s.current() || !free_pointer() {
            return None;
        }
        input
            .post(
                &[
                    Event::MouseMove { x: start.0, y: start.1 },
                    Event::MouseDown { button: Button::Left },
                ],
                Mode::Drive,
                binding,
            )
            .ok()?;
        let mut previous = start;
        let mut advance = |u: f64| {
            if !s.current() {
                return None;
            }
            on_path(previous)?;
            let (px, py) = point(u)?;
            input
                .post(&[Event::MouseMove { x: px, y: py }], Mode::Drive, binding)
                .ok()?;
            previous = (px, py);
            Some(())
        };
        motion((70. + distance.sqrt()).min(105.) as u64, &mut advance)?;
        advance(1.)?;
        if !s.current() {
            return None;
        }
        input
            .post(&[Event::MouseUp { button: Button::Left }], Mode::Drive, binding)
            .ok()?;
        Some(())
    })();
    // This also releases a held button on Stop, focus loss or a failed post.
    input.release_all().ok()?;
    result
}

// A verified lookup with no actionable target, before any input. A failed
// dispatch or missing readback is never interchangeable with this code.
const NO_CONTROL: i32 = -7;

// Custom canvases can accept text without exposing a text-range pattern.
// Require the original visible click to still hit the focused custom widget.
// Do not infer keyboard permission from a screenshot, label or window alone.
fn keyboard_target(
    s: &Selection,
    a: &IUIAutomation,
    e: &IUIAutomationElement,
    anchor: Option<[i64; 2]>,
    rendered_word: bool,
) -> Option<()> {
    unsafe {
        if rendered_word {
            if e.CurrentControlType().ok()? != UIA_ImageControlTypeId || anchor.is_none()
                || e.GetCurrentPatternAs::<IUIAutomationTextPattern>(UIA_TextPatternId).is_ok()
                || e.GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId).is_ok()
            {
                return None;
            }
            controls::selected_word(s, a, e)?;
        } else if e.CurrentControlType().ok()? != UIA_CustomControlTypeId {
            return inspect(e, true, false);
        }
        if e.GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
            .is_ok()
        {
            return inspect(e, true, false);
        }
        let [x, y] = anchor?;
        inspect(e, false, true)?;
        if !s.current()
            || !free_pointer()
            || !e.CurrentHasKeyboardFocus().ok()?.as_bool()
            || !e.CurrentIsKeyboardFocusable().ok()?.as_bool()
            || !e.CurrentIsEnabled().ok()?.as_bool()
            || e.CurrentIsOffscreen().ok()?.as_bool()
        {
            return None;
        }
        for value in [
            e.CurrentName().ok()?,
            e.CurrentClassName().ok()?,
            e.CurrentAutomationId().ok()?,
        ] {
            let label = value.to_string();
            if !label.is_empty() && !controls::safe_label(&label) {
                return None;
            }
        }
        let point = s.address(x, y)?;
        on_path(point)?;
        let hit = a
            .ElementFromPoint(POINT {
                x: point.0.floor() as i32,
                y: point.1.floor() as i32,
            })
            .ok()?;
        if !a.CompareElements(e, &hit).ok()?.as_bool() {
            if !rendered_word {
                return None;
            }
            controls::page_layer(s, a, e, &hit, POINT { x: point.0.floor() as i32, y: point.1.floor() as i32 })?;
        }
        on_path(point)?;
        (s.current() && a.CompareElements(e, &a.GetFocusedElement().ok()?).ok()?.as_bool()).then_some(())
    }
}

// Non-text keys are scoped to one active drawing surface. A text box,
// list item, button, foreign provider or modifier must never inherit them.
fn canvas_target(s: &Selection, a: &IUIAutomation, e: &IUIAutomationElement, anchor: Option<[i64; 2]>) -> Option<()> {
    unsafe {
        let role = e.CurrentControlType().ok()?;
        if ![UIA_CustomControlTypeId, UIA_PaneControlTypeId, UIA_WindowControlTypeId].contains(&role)
            || e.CurrentProcessId().ok()? as u32 != s.pid
            || e.GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId).is_ok()
            || e.GetCurrentPatternAs::<IUIAutomationTextPattern>(UIA_TextPatternId).is_ok()
            || !e.CurrentHasKeyboardFocus().ok()?.as_bool()
            || !e.CurrentIsEnabled().ok()?.as_bool()
            || e.CurrentIsOffscreen().ok()?.as_bool()
            || !free_pointer()
            || [16, 17, 18, 91, 92].iter().any(|&k| GetAsyncKeyState(k) < 0)
        {
            return None;
        }
        inspect(e, false, true)?;
        if let Some([x, y]) = anchor {
            let pt = s.address(x, y)?;
            on_path(pt)?;
            let hit = a.ElementFromPoint(POINT { x: pt.0.floor() as i32, y: pt.1.floor() as i32 }).ok()?;
            if !a.CompareElements(e, &hit).ok()?.as_bool() {
                return None;
            }
        }
        s.current().then_some(())
    }
}

fn literal_selection(len: usize) -> Option<Vec<Event>> {
    if !(1..=32).contains(&len) {
        return None;
    }
    let mut events = chord("left")?;
    for _ in 0..len {
        events.extend(chord("shift+right")?);
    }
    Some(events)
}

fn single_replacement(text: &str) -> bool {
    (1..=32).contains(&text.chars().count()) && text.chars().all(char::is_alphanumeric)
}

fn execute(s: &Selection, step: Step, expected: Option<u64>) -> Option<bool> {
    if !s.current() {
        return None;
    }
    let a = automation()?;
    focus(&a, false)?;
    match step {
        Step::SetRange { ref text, .. }
        | Step::SetValue { ref text, .. }
        | Step::SetToggle { ref text, .. }
        | Step::Choose { ref text }
        | Step::Expand { ref text }
        | Step::Collapse { ref text }
        | Step::Invoke { ref text } => return controls::perform(s, &a, &step, text, expected, false),
        _ if expected.is_some() => return None,
        Step::ClickLabel { text } => {
            let (x, y) = label_point(s, &a, &text)?;
            return execute(s, Step::Click { x, y }, None);
        }
        Step::SelectText { text } => {
            if text.trim().is_empty() || text.len() > 512 {
                return None;
            }
            unsafe {
                let e = a.GetFocusedElement().ok()?;
                inspect(&e, true, false)?;
                let p = e
                    .GetCurrentPatternAs::<IUIAutomationTextPattern>(UIA_TextPatternId)
                    .ok()?;
                controls::select_unique(s, &a, &e, &p, text)
            }
        }
        Step::Type { text, anchor, word_extent } => {
            if text.is_empty() || text.len() > 4096 || text.chars().any(char::is_control) {
                return None;
            }
            // Preserve the six-character focus checkpoint without a timer
            // between characters. Each batch rechecks the visible target.
            let first = unsafe { a.GetFocusedElement() }.ok()?;
            let rendered_word = word_extent.is_some() && unsafe { first.CurrentControlType().ok()? } == UIA_ImageControlTypeId;
            if rendered_word && !single_replacement(&text) {
                return None;
            }
            keyboard_target(s, &a, &first, anchor, rendered_word)?;
            // Some editors include a separator in double-click selection. Collapse
            // to its start and cover just the original literal, before any write.
            let witness = if rendered_word {
                let meter = controls::selected_word(s, &a, &first)?;
                s.post(&literal_selection(word_extent?)?)?;
                Some(meter)
            } else {
                None
            };
            let chars = text.chars().collect::<Vec<_>>();
            // Replace one verified selection atomically. An interruption can
            // never turn the tail into a second, unselected insertion.
            for batch in chars.chunks(if rendered_word { chars.len() } else { 6 }) {
                let current = unsafe { a.GetFocusedElement() }.ok()?;
                if !unsafe { a.CompareElements(&first, &current) }.ok()?.as_bool() {
                    return None;
                }
                keyboard_target(s, &a, &current, anchor, rendered_word)?;
                s.post(&[Event::Unicode {
                    text: batch.iter().collect(),
                }])?;
            }
            if let Some((meter, total)) = witness {
                let end = Instant::now() + Duration::from_millis(500);
                loop {
                    if !s.current() || !unsafe { a.CompareElements(&first, &a.GetFocusedElement().ok()?) }.ok()?.as_bool() {
                        return None;
                    }
                    if controls::unchanged_total(&meter, total) {
                        break;
                    }
                    if Instant::now() >= end {
                        return None;
                    }
                    std::thread::sleep(Duration::from_millis(12));
                }
            }
            Some(())
        }
        Step::Key { key, anchor } => {
            let focused = unsafe { a.GetFocusedElement() }.ok()?;
            let events = if matches!(key.as_str(), "escape" | "delete") {
                let keys = canvas_key(&key, anchor.is_some())?;
                canvas_target(s, &a, &focused, anchor)?;
                keys
            } else {
                keyboard_target(s, &a, &focused, anchor, false)?;
                chord(&key)?
            };
            if !unsafe { a.CompareElements(&focused, &a.GetFocusedElement().ok()?) }
                .ok()?
                .as_bool()
            {
                return None;
            }
            s.post(&events)
        }
        Step::Drag { x, y, end_x, end_y } => drag(s, &a, x, y, end_x, end_y),
        Step::Move { x, y }
        | Step::Click { x, y }
        | Step::RightClick { x, y }
        | Step::DoubleClick { x, y }
        | Step::Scroll { x, y, .. } => {
            let (frame_x, frame_y) = (x, y);
            let (x, y) = s.address(frame_x, frame_y)?;
            if let Step::Scroll { lines, .. } = step {
                if lines == 0 || !(-8..=8).contains(&lines) {
                    return None;
                }
            }
            approach(s, (x, y))?;
            s.address(frame_x, frame_y)?;
            let mut e = vec![Event::MouseMove { x, y }];
            match step {
                Step::Scroll { lines, .. } => {
                    e.push(Event::Scroll { dx: 0, dy: lines });
                }
                Step::Move { .. } => {}
                _ => {
                    let point = POINT {
                        x: x.floor() as i32,
                        y: y.floor() as i32,
                    };
                    let hit = unsafe { a.ElementFromPoint(point) }.ok()?;
                    inspect(&hit, false, true)?;
                    if unsafe { GetAncestor(WindowFromPoint(point), GA_ROOT) } != probe::hwnd(s.hwnd) {
                        return None;
                    }
                    for _ in 0..if matches!(step, Step::DoubleClick { .. }) { 2 } else { 1 } {
                        let button = if matches!(step, Step::RightClick { .. }) {
                            Button::Right
                        } else {
                            Button::Left
                        };
                        e.push(Event::MouseDown { button });
                        e.push(Event::MouseUp { button });
                    }
                }
            }
            if !free_pointer() {
                return None;
            }
            s.post(&e)
        }
    }?;
    Some(true)
}

#[cfg(test)]
#[test]
fn pointer_budget_is_bounded_and_nearby_targets_are_immediate() {
    assert_eq!(travel_ms(0.), 0);
    assert_eq!(travel_ms(35.), 0);
    assert!(travel_ms(245.) > travel_ms(36.));
    assert_eq!(travel_ms(24000.), 62);
    motion(0, |_| panic!("no intermediate events")).unwrap();
}

#[unsafe(no_mangle)]
pub extern "C" fn ff_revoke(epoch: u64) {
    REVOKED.fetch_max(epoch, Ordering::SeqCst);
}

/// # Safety
/// The worker owns a live Selection for the duration of the call.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ff_current(s: *const Selection) -> i32 {
    i32::from(init() && unsafe { s.as_ref() }.is_some_and(Selection::current))
}
/// Bind the geometry for a first named lookup without enumerating fields.
/// # Safety
/// The caller owns the selection exclusively for the duration of the call.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ff_control_bounds(s: *mut Selection) -> i32 {
    let Some(s) = (unsafe { s.as_mut() }) else { return 0 };
    if !init() {
        return 0;
    }
    let Some(rect) = s.bounds() else { return 0 };
    if s.rect == [0; 4] {
        s.rect = rect;
    }
    i32::from(s.rect == rect)
}
/// # Safety
/// The worker owns the Selection and an exclusive buffer of capacity len.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ff_frame(s: *mut Selection, dst: *mut u8, len: usize) -> i32 {
    unsafe { ff_frame_content(s, dst, len, std::ptr::null_mut()) }
}

fn relative_document([x, y, w, h]: [i32; 4], r: RECT) -> Option<[f64; 4]> {
    if w <= 0 || h <= 0 {
        return None;
    }
    let dx = |p| ((f64::from(p) - f64::from(x)) / f64::from(w)).clamp(0., 1.);
    let dy = |p| ((f64::from(p) - f64::from(y)) / f64::from(h)).clamp(0., 1.);
    let region = [dx(r.left), dy(r.top), dx(r.right), dy(r.bottom)];
    ((region[2] - region[0]) >= 0.40 && (region[3] - region[1]) >= 0.30).then_some(region)
}

fn document_region(a: &IUIAutomation, s: &Selection) -> Option<[f64; 4]> {
    unsafe {
        let root = a.ElementFromHandle(probe::hwnd(s.hwnd)).ok()?;
        let walker = a.ControlViewWalker().ok()?;
        let mut element = a.GetFocusedElement().ok()?;
        let mut result = None;
        for _ in 0..48 {
            if a.CompareElements(&root, &element).ok()?.as_bool() {
                return result;
            }
            if element.CurrentControlType().ok()? == UIA_DocumentControlTypeId {
                result = relative_document(s.rect, element.CurrentBoundingRectangle().ok()?);
            }
            element = walker.GetParentElement(&element).ok()?;
        }
    }
    None
}

/// # Safety
/// Same as ff_frame. If supplied, area points to four writable u32s.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ff_frame_content(s: *mut Selection, dst: *mut u8, len: usize, area: *mut [u32; 4]) -> i32 {
    let Some(s) = (unsafe { s.as_mut() }) else {
        return 0;
    };
    if dst.is_null() || !init() {
        return 0;
    }
    let Some(rect) = s.bounds() else {
        return 0;
    };
    s.rect = rect;
    let Some(a) = automation() else {
        return 0;
    };
    if focus(&a, false).is_none() {
        return 0;
    }
    let region = unsafe { area.as_mut() }.map(|out| (document_region(&a, s).unwrap_or([0., 0., 1., 1.]), out));
    let Ok((bytes, pixels)) = capture::selected_region(s.hwnd, || s.current(), region) else {
        return 0;
    };
    if bytes.len() > len || bytes.len() > 512 * 1024 || focus(&a, false).is_none() || !s.current() {
        return 0;
    }
    s.pixels = pixels;
    unsafe {
        std::ptr::copy_nonoverlapping(bytes.as_ptr(), dst, bytes.len());
    }
    bytes.len() as i32
}
/// # Safety
/// The worker owns a live Selection and a valid UTF-8 buffer of len bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ff_step(s: *const Selection, bytes: *const u8, len: usize) -> i32 {
    // Retain the Boolean ABI for older hosts.
    i32::from(unsafe { ff_step_status(s, bytes, len) } == 1)
}
fn step_status(outcome: Option<bool>) -> i32 {
    match outcome {
        Some(true) => 1,
        Some(false) => NO_CONTROL,
        None => 0,
    }
}
/// # Safety
/// Same live selection and exclusive UTF-8 buffer contract as ff_step.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ff_step_status(s: *const Selection, bytes: *const u8, len: usize) -> i32 {
    unsafe { ff_step_ref(s, bytes, len, 0) }
}
/// # Safety
/// Same exclusive input contract as ff_step_status. Only the local worker
/// supplies a prior control token. Zero requests an ordinary named action.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ff_step_ref(s: *const Selection, bytes: *const u8, len: usize, id: u64) -> i32 {
    let Some(s) = (unsafe { s.as_ref() }) else {
        return 0;
    };
    if bytes.is_null() || !(1..=8192).contains(&len) || !init() {
        return 0;
    }
    let Ok(step) = serde_json::from_slice(unsafe { std::slice::from_raw_parts(bytes, len) }) else {
        return 0;
    };
    step_status(execute(s, step, (id != 0).then_some(id)))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    #[ignore = "requires an explicitly scoped test document with one selected word"]
    fn selected_word_readback_never_sends_input() {
        let hwnd: isize = std::env::var("TENTAPILOT_TEST_FRONT").unwrap().parse().unwrap();
        assert!(init());
        let h = probe::hwnd(hwnd);
        assert!(foreground_matches(h));
        let pid = probe::pid_of(h);
        let mut s = Selection {
            hwnd, pid, started: probe::start_time(pid).unwrap(), epoch: 1, rect: [0; 4], pixels: [0; 2],
        };
        s.rect = s.bounds().unwrap();
        let [x, y, w, h] = s.rect;
        s.pixels = [w as u32, h as u32];
        let (px, py) = cursor().unwrap();
        let anchor = [px as i64 - i64::from(x), py as i64 - i64::from(y)];
        let a = automation().unwrap();
        let page = unsafe { a.GetFocusedElement() }.unwrap();
        assert_eq!(unsafe { page.CurrentControlType() }.unwrap(), UIA_ImageControlTypeId);
        assert!(controls::selected_word(&s, &a, &page).is_some(), "selection witness");
        assert!(keyboard_target(&s, &a, &page, None, true).is_none());
        assert!(keyboard_target(&s, &a, &page, Some(anchor), false).is_none());
        assert!(keyboard_target(&s, &a, &page, Some(anchor), true).is_some(), "anchored keyboard target");
    }
    #[test]
    fn clip_document_to_window_across_monitors() {
        let win = [-1280, 80, 1280, 800];
        let r = RECT {
            left: -1600,
            top: 180,
            right: -160,
            bottom: 970,
        };
        assert_eq!(relative_document(win, r), Some([0., 0.125, 0.875, 1.]));
        assert!(relative_document(win, RECT { right: -1200, ..r }).is_none());
        assert!(relative_document(win, RECT { bottom: 0, ..r }).is_none());
    }
    #[test]
    fn visual_discovery_only_follows_a_clean_lookup_miss() {
        assert_eq!(step_status(Some(false)), -7);
        assert_eq!(step_status(None), 0);
        assert_eq!(step_status(Some(true)), 1);
    }
    #[test]
    fn canvas_keys_are_distinct_from_text_shortcuts() {
        assert!(chord("delete").is_none() && chord("escape").is_none());
        assert!(canvas_key("delete", false).is_none());
        assert!(canvas_key("shift+delete", true).is_none());
        assert!(canvas_key("enter", true).is_none());
        assert_eq!(canvas_key("escape", false).unwrap().len(), 2);
        let events = canvas_key("delete", true).unwrap();
        assert!(matches!(&events[0], Event::KeyDown { key } if key == "forwarddelete"));
        assert!(matches!(&events[1], Event::KeyUp { key } if key == "forwarddelete"));
    }
    #[test]
    fn rendered_replacement_never_carries_a_command_or_more_than_one_word() {
        assert!(single_replacement("new"));
        assert_eq!(literal_selection(5).unwrap().len(), 2 + 4 * 5);
        assert!(literal_selection(0).is_none() && literal_selection(33).is_none());
        for text in ["", "one two", "press\n", "a+b", &"x".repeat(33)] {
            assert!(!single_replacement(text));
        }
    }
    #[test]
    fn shortcuts_and_payloads_are_closed() {
        assert_eq!(chord("ctrl+b").unwrap().len(), 4);
        for key in ["ctrl+enter", "enter", "win+r", "alt+f4", "ctrl+v", "ctrl+l"] {
            assert!(chord(key).is_none());
        }
        assert!(serde_json::from_str::<Step>(r#"{"op":"click","x":50,"y":1,"hwnd":12}"#).is_err());
        assert!(serde_json::from_str::<Step>(r#"{"op":"shell","text":"x"}"#).is_err());
    }
}
