//! Select a precise range in one eligible foreground editor. No editor
//! contents, control objects or coordinates leave this module.
use super::super::super::{Button, Event, approach, chord, free_pointer};
use super::*;
use windows::Win32::UI::Accessibility::{TextPatternRangeEndpoint_End as END, TextPatternRangeEndpoint_Start as START};
#[path = "font_surface.rs"]
mod font_surface;
#[path = "passages.rs"]
mod passages;
use font_surface::format_passages;
#[path = "font_menu.rs"]
mod font_menu;
use font_menu::{Stage, activate_font_control, font_control, show_formatting, stage};

#[derive(Deserialize, Default)]
#[serde(deny_unknown_fields)]
struct Request {
    op: String,
    field: String,
    text: Option<String>,
    occurrence: Option<usize>,
    sentence: Option<usize>,
    line: Option<usize>,
    paragraph: Option<usize>,
    word: Option<usize>,
    item: Option<usize>,
    insert_item: Option<usize>,
    scope: Option<String>,
    replacement: Option<String>,
    // Private worker flag. Return the exact resulting selection for a dependent operation.
    #[serde(default)]
    select_result: bool,
    style: Option<String>,
    state: Option<String>,
    font: Option<String>,
    distinct_fonts: Option<String>,
    unit: Option<String>,
    first: Option<usize>,
    stride: Option<usize>,
    count: Option<usize>,
}

fn valid_request(v: &Request) -> bool {
    if v.select_result && (!v.field.eq_ignore_ascii_case("active editor")
        || v.insert_item.is_some() || v.scope.is_some()
        || !v.replacement.as_ref().is_some_and(|t| !t.trim().is_empty()
            && !t.contains(['\r','\n','\u{2028}','\u{2029}']))) {
        return false;
    }
    let ordinals = [v.line, v.paragraph, v.word];
    let scoped = ordinals.iter().any(Option::is_some);
    if scoped && (ordinals.iter().flatten().count() != 1
        || ordinals.into_iter().flatten().any(|n| !(1..=100).contains(&n))
        || v.insert_item.is_some() || v.item.is_some() || v.sentence.is_some() || v.scope.is_some()
        || v.unit.is_some() || v.distinct_fonts.is_some() || v.word.is_some() && v.text.is_some()) {
        return false;
    }
    if let Some(unit) = v.distinct_fonts.as_ref().or(v.unit.as_ref()) {
        let pattern = v.unit.is_some() && v.distinct_fonts.is_none()
            && matches!(v.style.as_deref(), Some("bold" | "italic" | "underline"))
            && matches!(v.state.as_deref(), Some("on" | "off"))
            && v.first.is_some_and(|n| (1..=v.count.unwrap_or(100)).contains(&n))
            && matches!(v.stride, Some(1..=100));
        let families = v.unit.is_none() && v.first.is_none() && v.stride.is_none()
            && v.style.is_none() && v.state.is_none();
        return v.op == "edit"
            && allowed(&v.field)
            && !key(&v.field).is_empty()
            && matches!(unit.as_str(), "items" | "paragraphs" | "lines" | "sentences")
            && v.count.is_none_or(|n| (2..=100).contains(&n))
            && v.text.is_none()
            && v.occurrence.is_none()
            && v.sentence.is_none()
            && v.item.is_none()
            && v.insert_item.is_none()
            && v.scope.is_none()
            && v.replacement.is_none()
            && (families || pattern)
            && v.font.is_none();
    }
    if v.first.is_some() || v.stride.is_some() {
        return false;
    }
    let plain = |s: &str| {
        !s.trim().is_empty()
            && s.len() <= 3200
            && !s.chars().any(char::is_control)
            && !s.to_lowercase().contains("javascript:")
    };
    if let Some(index) = v.insert_item {
        return v.op == "edit"
            && allowed(&v.field) && !key(&v.field).is_empty()
            && (1..=100).contains(&index)
            && v.count.is_none() && v.text.is_none() && v.item.is_none() && v.occurrence.is_none()
            && v.sentence.is_none() && v.scope.is_none() && v.style.is_none() && v.state.is_none()
            && v.font.is_none() && v.replacement.as_deref().is_some_and(|s| plain(s) && !s.contains(['\u{2028}', '\u{2029}']));
    }
    v.op == "edit"
        && v.count.is_none()
        && allowed(&v.field)
        && !key(&v.field).is_empty()
        && match (v.text.as_deref(), v.sentence, v.item, v.scope.as_deref()) {
            (None, None, None, None) => scoped && v.occurrence.is_none(),
            (Some(t), None, None | Some(1..=100), None) => plain(t) && (1..=100).contains(&v.occurrence.unwrap_or(1)),
            (None, Some(1..=100), None, None) | (None, None, Some(1..=100), None) => v.occurrence.is_none(),
            // Only explicit selection or formatting. A missing substring
            // must never turn a replacement into a whole-field rewrite.
            (None, None, None, Some("all")) => v.occurrence.is_none() && v.replacement.is_none(),
            _ => false,
        }
        && match (&v.replacement, v.style.as_deref(), v.state.as_deref(), &v.font) {
            (Some(t), None, None, None) => t.is_empty() || plain(t)
                || (v.field.eq_ignore_ascii_case("active editor") && !t.trim().is_empty()
                    && !t.to_lowercase().contains("javascript:") && line_text(t).is_some()),
            (None, Some("bold" | "italic" | "underline"), Some("on" | "off"), None) => true,
            (None, None, None, Some(font)) => {
                allowed(font) && font.len() <= 72 && font.chars().all(|c| c.is_alphanumeric() || matches!(c, ' ' | '-'))
            }
            (None, None, None, None) => true,
            _ => false,
        }
}

use passages::sentence;
fn position(source: &str, q: &Request) -> Option<(usize, usize)> {
    if let Some(index) = q.word {
        let mut start = 0;
        return source.split_inclusive(char::is_whitespace).filter_map(|part| {
            let offset = start;
            start += part.len();
            let l = part.find(char::is_alphanumeric)?;
            let (r, c) = part.char_indices().rev().find(|(_, c)| c.is_alphanumeric())?;
            Some((offset + l, offset + r + c.len_utf8()))
        }).nth(index.checked_sub(1)?);
    }
    let index = q.line.or(q.paragraph)?.checked_sub(1)?;
    let mut rows = Vec::new();
    let mut p = 0;
    for line in source.split_inclusive(['\n', '\r', '\u{2028}', '\u{2029}']) {
        let text = line.trim();
        let l = p + line.len() - line.trim_start().len();
        if !text.is_empty() {
            rows.push((l, l + text.len()));
        }
        p += line.len();
    }
    if q.paragraph.is_some() {
        // Blank-line blocks where available, otherwise one nonempty row per paragraph.
        let mut blocks: Vec<(usize, usize)> = Vec::new();
        for &(l, r) in &rows {
            if let Some(last) = blocks.last_mut() {
                let gap = source[last.1..l].replace("\r\n", "\n");
                if gap.matches(['\r', '\n', '\u{2028}', '\u{2029}']).count() == 1 {
                    last.1 = r;
                    continue;
                }
            }
            blocks.push((l, r));
        }
        if blocks.len() > 1 {
            return blocks.get(index).copied();
        }
    }
    rows.get(index).copied()
}

fn locate(source: &str, request: &Request) -> Option<(usize, usize)> {
    if request.line.is_some() || request.paragraph.is_some() || request.word.is_some() {
        let (l, r) = position(source, request)?;
        if request.text.is_none() {
            return Some((l, r));
        }
        let (start, end) = phrase(&source[l..r], request)?;
        return Some((l + start, l + end));
    }
    if let Some(index) = request.item {
        let entry = passages::item(source, index)?;
        let (start, mut end) = (entry.first()?.0, entry.last()?.1);
        if request.text.is_some() {
            // Resolve only inside the current logical entry. A missing phrase
            // never authorizes a whole-item change or a document-wide match.
            let (l, r) = phrase(&source[start..end], request)?;
            return Some((start + l, start + r));
        }
        if request.replacement.as_deref() == Some("") {
            // Include one following line ending, never the next entry,
            // its indentation, or a trailing signature.
            let rest = &source[end..];
            if rest.starts_with("\r\n") {
                end += 2;
            } else if rest.starts_with(['\r', '\n', '\u{2028}', '\u{2029}']) {
                end += rest.chars().next()?.len_utf8();
            }
        }
        return Some((start, end));
    }
    if request.scope.as_deref() == Some("all") {
        return (!source.trim().is_empty()).then_some((0, source.len()));
    }
    if let Some(index) = request.sentence {
        return sentence(source, index);
    }
    phrase(source, request)
}

fn phrase(source: &str, request: &Request) -> Option<(usize, usize)> {
    let phrase = request.text.as_deref()?;
    // Speech can lose capitalization. A style change on one unique ASCII
    // phrase is unambiguous. Replacements still require an exact match.
    if !source.contains(phrase)
        && phrase.is_ascii()
        && request.replacement.is_none()
        && request.occurrence.unwrap_or(1) == 1
    {
        let lower = source.to_ascii_lowercase();
        let folded = phrase.to_ascii_lowercase();
        let mut hits = lower.match_indices(&folded);
        let (start, _) = hits.next()?;
        return hits.next().is_none().then_some((start, start + phrase.len()));
    }
    let mut matches = source.match_indices(phrase);
    let (start, _) = matches.nth(request.occurrence.unwrap_or(1).checked_sub(1)?)?;
    if request.occurrence.is_none() && matches.next().is_some() {
        return None;
    }
    Some((start, start + phrase.len()))
}

fn content(pattern: &IUIAutomationTextPattern) -> Option<String> {
    let s = unsafe { pattern.DocumentRange().ok()?.GetText(32769).ok()?.to_string() };
    (s.len() <= 32768).then_some(s)
}
fn span(pattern: &IUIAutomationTextPattern, source: &str, start: usize, end: usize) -> Option<IUIAutomationTextRange> {
    if source.get(start..end)?.is_empty() {
        return None;
    }
    // A provider can return a successful FindText with displaced endpoints
    // after each line break. Reconstruct both prefixes independently. Never
    // infer a fixed shift or accept a neighboring occurrence of the phrase.
    found_span(pattern, source, start, end).or_else(|| indexed_item(pattern, source, start, end))
}
fn found_span(pattern: &IUIAutomationTextPattern, source: &str, start: usize, end: usize) -> Option<IUIAutomationTextRange> {
    if start == 0 && end == source.len() {
        let entire = unsafe { pattern.DocumentRange().ok()? };
        return (unsafe { entire.GetText(32769).ok()?.to_string() } == source).then_some(entire);
    }
    let needle = &source[start..end];
    let prior = source[..start].matches(needle).count();
    if prior >= 100 {
        return None;
    }
    unsafe {
        let rest = pattern.DocumentRange().ok()?;
        let needle = BSTR::from(needle);
        for index in 0..=prior {
            let hit = rest.FindText(&needle, false, false).ok()?;
            if index == prior {
                let prefix = pattern.DocumentRange().ok()?;
                prefix.MoveEndpointByRange(END, &hit, START).ok()?;
                if prefix.GetText(32769).ok()? != source[..start] || hit.GetText(32769).ok()? != source[start..end] {
                    return None;
                }
                return Some(hit);
            }
            rest.MoveEndpointByRange(START, &hit, END).ok()?;
        }
    }
    None
}

pub(in crate::window) fn select_unique(
    selection: &Selection,
    automation: &IUIAutomation,
    element: &IUIAutomationElement,
    pattern: &IUIAutomationTextPattern,
    text: String,
) -> Option<()> {
    let source = content(pattern)?;
    let request = Request { text: Some(text), ..Default::default() };
    let (left, right) = phrase(&source, &request)?;
    let range = span(pattern, &source, left, right)?;
    let current = || -> Option<()> {
        inspect(element, true, false)?;
        (content(pattern)? == source && selection.current()
            && unsafe { automation.CompareElements(element, &automation.GetFocusedElement().ok()?).ok()?.as_bool() })
            .then_some(())
    };
    current()?;
    unsafe { range.Select().ok()? };
    current()?;
    selected(pattern, &range)
}
fn same_tail(source: &str, offset: usize, expected: &str, actual: &str) -> bool {
    !expected.is_empty() && expected == actual && source.get(offset..) == Some(expected)
}
// Some accessibility providers cannot FindText past an inline formatting
// boundary or a paragraph break. Anchor each end independently and require
// an exact readback of the joined range before any selection or input.
fn joined_item(
    pattern: &IUIAutomationTextPattern,
    source: &str,
    left: usize,
    right: usize,
) -> Option<IUIAutomationTextRange> {
    use windows::Win32::UI::Accessibility::TextUnit_Character;
    let breaks = ['\r', '\n', '\u{2028}', '\u{2029}'];
    let text = source.get(left..right)?;
    let body = text.trim_end_matches(breaks);
    let first = body.split(breaks).next()?;
    let last = body.rsplit(breaks).next()?;
    if first.is_empty() || last.is_empty() {
        return None;
    }
    let range = span(pattern, source, left, left + first.len())?;
    unsafe {
        if first.len() != body.len() {
            let end = left + body.len();
            let tail = span(pattern, source, end - last.len(), end)?;
            range.MoveEndpointByRange(END, &tail, END).ok()?;
        }
        for _ in body.len()..right - left {
            if range.GetText(32769).ok()? == text {
                return Some(range);
            }
            if range.MoveEndpointByUnit(END, TextUnit_Character, 1).ok()? != 1 {
                return None;
            }
        }
        (range.GetText(32769).ok()? == text).then_some(range)
    }
}
// A provider may split one line across font runs and reject FindText even
// when its complete document text is readable. Probe actual range endpoints
// and compare both full prefixes before trusting any character-unit offset.
fn unit_counts(text: &str) -> Vec<i32> {
    let chars = text.chars().count();
    let utf16 = text.encode_utf16().count();
    let pairs = text.matches("\r\n").count();
    let mut counts = vec![chars as i32, utf16 as i32, (chars - pairs) as i32, (utf16 - pairs) as i32];
    counts.sort_unstable();
    counts.dedup();
    counts
}

fn indexed_item(
    pattern: &IUIAutomationTextPattern,
    source: &str,
    left: usize,
    right: usize,
) -> Option<IUIAutomationTextRange> {
    use windows::Win32::UI::Accessibility::TextUnit_Character;
    unsafe {
        let document = pattern.DocumentRange().ok()?;
        let prefix = |expected: &str| -> Option<IUIAutomationTextRange> {
            for count in unit_counts(expected) {
                let part = pattern.DocumentRange().ok()?;
                part.MoveEndpointByRange(END, &document, START).ok()?;
                if count > 0 && part.MoveEndpointByUnit(END, TextUnit_Character, count).ok() != Some(count) {
                    continue;
                }
                if part.GetText(32769).ok()? == expected {
                    return Some(part);
                }
            }
            None
        };
        let start = prefix(source.get(..left)?)?;
        let hit = prefix(source.get(..right)?)?;
        hit.MoveEndpointByRange(START, &start, END).ok()?;
        (hit.GetText(32769).ok()? == source.get(left..right)?).then_some(hit)
    }
}

fn selected(p: &IUIAutomationTextPattern, hit: &IUIAutomationTextRange) -> Option<()> {
    unsafe {
        let selection = p.GetSelection().ok()?;
        if selection.Length().ok()? != 1 {
            return None;
        }
        let r = selection.GetElement(0).ok()?;
        if r.CompareEndpoints(START, hit, START).ok()? != 0 {
            return None;
        }
        if r.CompareEndpoints(END, hit, END).ok()? == 0 {
            return Some(());
        }
        // Chromium can put the caret after an empty terminal node even
        // when the selected text exactly matches the final phrase. Only
        // accept that case with an identical start and the full suffix.
        let prefix = p.DocumentRange().ok()?;
        prefix.MoveEndpointByRange(END, hit, START).ok()?;
        let offset = prefix.GetText(32769).ok()?.to_string().len();
        let expected = hit.GetText(32769).ok()?.to_string();
        let actual = r.GetText(32769).ok()?.to_string();
        same_tail(&content(p)?, offset, &expected, &actual).then_some(())
    }
}
fn requested_format(r: &IUIAutomationTextRange, q: &Request) -> Option<bool> {
    unsafe {
        if let Some(font) = &q.font {
            let current = BSTR::try_from(&r.GetAttributeValue(UIA_FontNameAttributeId).ok()?)
                .ok()?
                .to_string();
            return Some(passages::family(&current) == passages::family(font));
        }
        let on = match q.style.as_deref()? {
            "bold" => i32::try_from(&r.GetAttributeValue(UIA_FontWeightAttributeId).ok()?).ok()? >= 600,
            "italic" => bool::try_from(&r.GetAttributeValue(UIA_IsItalicAttributeId).ok()?).ok()?,
            "underline" => i32::try_from(&r.GetAttributeValue(UIA_UnderlineStyleAttributeId).ok()?).ok()? != 0,
            _ => return None,
        };
        Some(on == (q.state.as_deref() == Some("on")))
    }
}
// Pointer fallback only when a unique visible control has no usable
// semantic action. Recheck the hit after travel.
fn click_format(s: &Selection, a: &IUIAutomation, e: &IUIAutomationElement) -> Option<()> {
    unsafe {
        inspect(e, false, true)?;
        if !visible(s, e) || !free_pointer() || !s.current() {
            return None;
        }
        let r = e.CurrentBoundingRectangle().ok()?;
        let point = POINT {
            x: r.left + (r.right - r.left) / 2,
            y: r.top + (r.bottom - r.top) / 2,
        };
        let (x, y) = (f64::from(point.x), f64::from(point.y));
        approach(s, (x, y))?;
        let hit = a.ElementFromPoint(point).ok()?;
        inspect(&hit, false, true)?;
        if !a.CompareElements(&hit, e).ok()?.as_bool() {
            let parent = a.ControlViewWalker().ok()?.GetParentElement(&hit).ok()?;
            if !a.CompareElements(&parent, e).ok()?.as_bool() {
                return None;
            }
        }
        if !visible(s, e) || !free_pointer() || !s.current() {
            return None;
        }
        s.post(&[
            Event::MouseMove { x, y },
            Event::MouseDown { button: Button::Left },
            Event::MouseUp { button: Button::Left },
        ])
    }
}

// Replace the selected range only in a verified multiline edit control.
// Sending Return to an unknown editor could submit the enclosing form.
fn insert_line(
    s: &Selection, element: &IUIAutomationElement, value: Option<&str>, ready: impl Fn() -> Option<()>,
) -> Option<i32> {
    use windows::Win32::{
        Foundation::{LPARAM, WPARAM},
        UI::WindowsAndMessaging::*,
    };
    unsafe {
        let child = element.CurrentNativeWindowHandle().ok()?;
        let mut buf = [0u16; 160];
        let n = GetClassNameW(child, &mut buf);
        let class = String::from_utf16_lossy(&buf[..n as usize]).to_lowercase();
        let style = GetWindowLongW(child, GWL_STYLE);
        if !(class == "edit" || class.starts_with("windowsforms10.edit.") || class.starts_with("richedit"))
            || style & (0x04 | 0x20 | 0x800) != 0x04
            || child == probe::hwnd(s.hwnd) || GetAncestor(child, GA_ROOT) != probe::hwnd(s.hwnd)
        {
            return Some(0);
        }
        ready()?;
        if !s.current() || probe::pid_of(child) != s.pid || element.CurrentNativeWindowHandle().ok()? != child {
            return None;
        }
        let Some(value) = value else { return Some(1) }; // capability probe, no input
        // An empty replacement must still point to a terminated string.
        let wide: Vec<u16> = value.encode_utf16().chain([0]).collect();
        const EM_REPLACESEL: u32 = 0xc2;
        let result = SendMessageTimeoutW(child, EM_REPLACESEL, WPARAM(1), LPARAM(wide.as_ptr() as isize),
            SMTO_ABORTIFHUNG, 350, None);
        Some(if result.0 == 0 { -2 } else { 1 })
    }
}

// Private host protocol. The child handle comes from the already bound
// UIA caret. Never accept a model-supplied target or inject a Return key.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Caret {
    op: String,
    child: isize,
    text: Option<String>,
    revision: Option<Revision>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Revision {
    before: String,
    target: String,
    after: String,
    selection: bool,
}

fn line_text(text: &str) -> Option<String> {
    (text == "\n"
        || text.contains('\n') && !text.trim().is_empty() && text.chars().count() <= 800
            && text.chars().all(|c| c == '\n' || (!c.is_control()
                && !matches!(c, '\u{2028}'..='\u{202e}' | '\u{2066}'..='\u{2069}'))))
        .then(|| text.replace('\n', "\r\n"))
}

// Compare all three regions against the native document. UI Automation
// providers differ on line endings. Compute byte offsets in the raw text.
fn lines(s: &str) -> String {
    s.replace("\r\n", "\n").replace('\r', "\n")
}

fn revision_span(document: &str, q: &Revision) -> Option<(usize, usize)> {
    if q.target.is_empty() || lines(document) != format!("{}{}{}", q.before, q.target, q.after) {
        return None;
    }
    let mut offset = 0;
    let mut chars = document.chars().peekable();
    let mut take = |part: &str| -> Option<usize> {
        for _ in part.chars() {
            let ch = chars.next()?;
            offset += ch.len_utf8();
            if ch == '\r' && chars.peek() == Some(&'\n') {
                chars.next();
                offset += 1;
            }
        }
        Some(offset)
    };
    Some((take(&q.before)?, take(&q.target)?))
}

// Keep the original prefix and suffix as the authority, even when the new
// wording already exists elsewhere. Offsets used by UIA can differ from
// normalized Unicode offsets used by the worker.
fn result_span(current: &str, original: &str, left: usize, right: usize, insert: &str) -> Option<(usize, usize, i32)> {
    let change = Revision {
        before: lines(original.get(..left)?),
        target: lines(insert),
        after: lines(original.get(right..)?),
        selection: false,
    };
    let (start, end) = revision_span(current, &change)?;
    // For select_result only, positive receipts are one-based character
    // positions. A failed selection after a verified edit is never retried.
    let position = i32::try_from(change.before.chars().count() + 1).ok()?;
    Some((start, end, position))
}

// The planner describes the final passage. Infer the smallest contiguous
// change locally, keeping identical runs (and their formatting) in place.
// Bounds are UTF-8 offsets inside the ONE already-resolved passage.
fn edit_delta<'a>(original: &str, (left, right): (usize, usize), result: &'a str)
    -> Option<(usize, usize, &'a str)>
{
    let prior = original.get(left..right)?;
    let common = |a: char, b: char| (a == b).then_some(a.len_utf8());
    let prefix: usize = prior.chars().zip(result.chars()).map_while(|(a,b)| common(a,b)).sum();
    let suffix: usize = prior[prefix..].chars().rev().zip(result[prefix..].chars().rev())
        .map_while(|(a,b)| common(a,b)).sum();
    Some((left + prefix, right - suffix, &result[prefix..result.len() - suffix]))
}

// A plain revision and a revision followed by formatting have the same
// commit rule. After a possible write only readbacks can establish success.
fn submit_once(native: Option<i32>, fallback: impl FnOnce() -> Option<()>) -> Option<()> {
    match native? {
        0 => fallback(), // the control declined before input
        1 | -2 => Some(()), // accepted or possibly delivered
        _ => None,
    }
}

fn read_back<P>(
    mut read: impl FnMut() -> Option<(P, String)>,
    mut check: impl FnMut(&P, &str) -> Option<i32>,
) -> Option<i32> {
    for _ in probes(330) {
        let Some((provider, current)) = read() else { return Some(-11) };
        if let Some(status) = check(&provider, &current) {
            return Some(status);
        }
    }
    Some(-2)
}

fn revise_document(
    original: &str,
    bounds: (usize, usize),
    result: &str,
    replace: impl FnOnce(usize, usize, &str) -> Option<()>,
    mut read: impl FnMut() -> Option<((), String)>,
) -> Option<i32> {
    let (start, end, change) = edit_delta(original, bounds, result)?;
    if start == end && change.is_empty() {
        return (read()?.1 == original).then_some(1);
    }
    let expected = lines(&format!("{}{}{}", &original[..bounds.0], result, &original[bounds.1..]));
    replace(start, end, change)?;
    read_back(read, |_, current| (lines(current) == expected).then_some(1))
}

// A dependent edit needs the result range, not an acknowledgement that input
// was sent. Only an unsupported capability (0) permits another input method.
// An uncertain delivery (-2) goes straight to readback, never a second write.
fn write_and_retain<P>(
    original: &str,
    bounds: (usize, usize),
    insert: &str,
    native: impl FnOnce() -> Option<i32>,
    type_once: impl FnOnce() -> Option<()>,
    read: impl FnMut() -> Option<(P, String)>,
    mut select: impl FnMut(&P, &str, usize, usize) -> Option<()>,
) -> Option<i32> {
    submit_once(native(), type_once)?;
    read_back(read, |provider, current| {
        let (start, end, position) = result_span(current, original, bounds.0, bounds.1, insert)?;
        Some(if select(provider, current, start, end).is_some() { position } else { -10 })
    })
}

// A write can replace the accessibility pattern, change the caption, or
// collapse the selection. Reacquire the same focused element and all its
// eligibility checks. A new caption alone does not identify a different field.
fn revised_editor(s: &Selection, a: &IUIAutomation, f: &Field) -> Option<IUIAutomationTextPattern> {
    if !s.current() {
        return None;
    }
    unsafe {
        let live = a.GetFocusedElement().ok()?;
        if !a.CompareElements(&live, &f.element).ok()?.as_bool() || !live.CurrentHasKeyboardFocus().ok()?.as_bool() {
            return None;
        }
        inspect(&live, true, false)?;
        let current = field(s, live)?;
        current.element.GetCurrentPatternAs::<IUIAutomationTextPattern>(UIA_TextPatternId).ok()
    }
}

fn retain_result(
    s: &Selection,
    a: &IUIAutomation,
    f: &Field,
    p: &IUIAutomationTextPattern,
    current: &str,
    start: usize,
    end: usize,
) -> Option<()> {
    let hit = span(p, current, start, end)?;
    let verify = || -> Option<()> {
        let fresh = revised_editor(s, a, f)?;
        (content(&fresh)? == current && s.current()).then_some(())
    };
    // The provider may publish the caret later than the text. Only take
    // over a collapsed caret at the exact end of the replacement. Compare
    // the prefix as well for providers with an extra inline endpoint.
    let aligned = || unsafe {
        let ranges = p.GetSelection().ok()?;
        if ranges.Length().ok()? != 1 { return None; }
        let caret = ranges.GetElement(0).ok()?;
        if caret.CompareEndpoints(START, &caret, END).ok()? != 0 { return None; }
        if caret.CompareEndpoints(START, &hit, END).ok()? == 0 { return Some(true); }
        let prefix = p.DocumentRange().ok()?;
        prefix.MoveEndpointByRange(END, &caret, START).ok()?;
        Some(prefix.GetText(32769).ok()?.to_string() == current.get(..end)?)
    };
    for _ in probes(180) {
        if !s.current() { return None; }
        if selected(p, &hit).is_some() {
            return verify();
        }
        if aligned()? { break; }
    }
    verify()?;
    if !aligned()? || !s.current() { return None; }
    unsafe { hit.Select().ok()?; }
    for _ in probes(180) {
        if !s.current() { return None; }
        if selected(p, &hit).is_some() {
            return verify();
        }
    }
    None
}

impl Caret {
    fn document_probe(&self) -> bool {
        self.op == "probe_document" && self.text.is_none() && self.revision.is_none()
    }
}

fn insert_at_caret(s: &Selection, request: Caret) -> Option<i32> {
    // A read-only capability check may observe a selection. It cannot carry
    // input, move the caret, or relax the collapsed-caret requirement for input.
    let reading = request.document_probe();
    if (request.op != "insert_caret" && !reading) || request.child == 0 || !s.current() {
        return None;
    }
    let value = match request.text {
        None => None,
        Some(t) if request.revision.is_some() && !t.contains('\n')
            && t.chars().count() <= 800 && t.chars().all(|c| !c.is_control()
                && !matches!(c, '\u{2028}'..='\u{202e}' | '\u{2066}'..='\u{2069}')) => Some(t),
        Some(t) => Some(line_text(&t)?),
    };
    let a = automation()?;
    let element = unsafe { a.GetFocusedElement().ok()? };
    insert_line(s, &element, value.as_deref(), || unsafe {
        inspect(&element, true, false)?;
        if element.CurrentNativeWindowHandle().ok()?.0 as isize != request.child
            || !element.CurrentHasKeyboardFocus().ok()?.as_bool()
            || !element.CurrentIsEnabled().ok()?.as_bool() || element.CurrentIsOffscreen().ok()?.as_bool()
            || !a.CompareElements(&element, &a.GetFocusedElement().ok()?).ok()?.as_bool() {
            return None;
        }
        let p = element.GetCurrentPatternAs::<IUIAutomationTextPattern>(UIA_TextPatternId).ok()?;
        let ranges = p.GetSelection().ok()?;
        if ranges.Length().ok()? != 1 { return None; }
        let r = ranges.GetElement(0).ok()?;
        let collapsed = r.CompareEndpoints(START, &r, END).ok()? == 0;
        if let Some(q) = &request.revision {
            let whole = q.before.is_empty() && q.after.is_empty();
            if (q.selection && collapsed) || (!q.selection && !collapsed && !whole) { return None; }
            let document = content(&p)?;
            let (start, end) = revision_span(&document, q)?;
            let target = span(&p, &document, start, end)?;
            if q.selection && (r.CompareEndpoints(START, &target, START).ok()? != 0
                || r.CompareEndpoints(END, &target, END).ok()? != 0) {
                return None;
            }
            if value.is_none() { return Some(()); } // a probe must never select
            if !s.current() || !element.CurrentHasKeyboardFocus().ok()?.as_bool() { return None; }
            if !q.selection { target.Select().ok()?; }
            let ranges = p.GetSelection().ok()?;
            if ranges.Length().ok()? != 1 { return None; }
            let range = ranges.GetElement(0).ok()?;
            let prefix = p.DocumentRange().ok()?;
            prefix.MoveEndpointByRange(END, &range, START).ok()?;
            if lines(&prefix.GetText(32769).ok()?.to_string()) != q.before
                || lines(&range.GetText(32769).ok()?.to_string()) != q.target
                || content(&p)? != document || !element.CurrentHasKeyboardFocus().ok()?.as_bool()
                || !a.CompareElements(&element, &a.GetFocusedElement().ok()?).ok()?.as_bool() {
                return None;
            }
        } else if !collapsed && !reading {
            return None;
        }
        Some(())
    })
}

fn apply_range(s: &Selection, q: &Request) -> Option<i32> {
    if !s.current() || !valid_request(q) {
        return None;
    }
    let a = automation()?;
    focus(&a, false)?;
    let root = unsafe { a.ElementFromHandle(probe::hwnd(s.hwnd)) }.ok()?;
    if q.distinct_fonts.is_some() || q.font.is_some() {
        stage(Stage::Editor);
    }
    let mut candidates = Vec::new();
    for _ in probes(125) {
        candidates = query(s, &a, &root, true)?;
        if !candidates.is_empty() {
            break;
        }
    }
    let want = key(&q.field);
    if let Some(unit) = q.distinct_fonts.as_ref().or(q.unit.as_ref()) {
        return Some(format_passages(s, &a, &root, &candidates, &want, unit, q));
    }
    // Resolve the active editor by actual keyboard focus for *every*
    // range action, including selection and non-empty replacement.
    let active_range = matches!(want.as_str(), "activeeditor" | "currenteditor" | "focusededitor");
    let mut found = candidates.iter().filter(|f| {
        if active_range {
            unsafe { f.element.CurrentHasKeyboardFocus() }.is_ok_and(|v| v.as_bool())
        } else {
            key(&f.name) == want
        }
    });
    let mut candidate = found.next();
    if found.next().is_some() {
        return Some(0);
    }
    // Focus may remain on a single-line heading. Never choose another
    // document when a multiline editor already owns keyboard focus.
    if active_range && (q.insert_item.is_some() || q.item.is_some() && q.replacement.as_deref() == Some("")) {
        let multiline = |field: &Field| -> Option<bool> {
            if !readable(s, field) { return None; }
            let text = unsafe { field.element.GetCurrentPatternAs::<IUIAutomationTextPattern>(UIA_TextPatternId) }.ok()?;
            Some(content(&text)?.trim().contains(['\r', '\n', '\u{2028}', '\u{2029}']))
        };
        if !candidate.is_some_and(|field| multiline(field) != Some(false)) {
            let mut bodies = candidates.iter().filter(|field| multiline(field) == Some(true));
            candidate = bodies.next();
            if bodies.next().is_some() { return Some(0); }
        }
    }
    let Some(f) = candidate else { return Some(0) };
    inspect(&f.element, true, false)?;
    let Ok(pattern) = (unsafe {
        f.element
            .GetCurrentPatternAs::<IUIAutomationTextPattern>(UIA_TextPatternId)
    }) else {
        // The named field exists, but it has no usable range interface.
        // No formatting, keystroke or replacement was attempted.
        return readable(s, f).then_some(0);
    };
    let original = content(&pattern)?;
    let addition;
    let (left, right) = if let Some(index) = q.insert_item {
        let Some((at, line)) = passages::insertion(&original, index, q.replacement.as_deref()?) else {
            return Some(0);
        };
        addition = Some(line);
        (at, at)
    } else {
        addition = None;
        let Some(span) = locate(&original, q) else { return Some(0) };
        span
    };
    if q.replacement.as_deref() == Some("")
        && (left >= right || (original[..left].trim().is_empty() && original[right..].trim().is_empty()))
    {
        return Some(0);
    }
    if !readable(s, f) {
        return None;
    }
    let focused = || -> Option<()> {
        (readable(s, f)
            && unsafe {
                a.CompareElements(&a.GetFocusedElement().ok()?, &f.element)
                    .ok()?
                    .as_bool()
            })
        .then_some(())
    };
    if q.font.is_some() {
        stage(Stage::Selection);
    }
    if q.font.is_some() && font_control(s, &a, &root, "Font").is_none() && show_formatting(s, &a, &root).is_some() {
        for _ in probes(180) {
            if !s.current() {
                return None;
            }
            if font_control(s, &a, &root, "Font").is_some() {
                break;
            }
        }
        if !s.current() || content(&pattern)? != original {
            return None;
        }
    }
    unsafe { f.element.SetFocus() }.ok()?;
    for _ in probes(150) {
        if !s.current() {
            return None;
        }
        if focused().is_some() {
            break;
        }
    }
    focused()?;
    let type_once = |insert: &str| -> Option<()> {
        let chars: Vec<_> = insert.chars().collect();
        for chunk in chars.chunks(16) {
            focused()?;
            s.post(&[Event::Unicode { text: chunk.iter().collect() }])?;
        }
        Some(())
    };
    let erase = |ready: &dyn Fn() -> Option<()>| -> Option<i32> {
        use windows::Win32::UI::Input::KeyboardAndMouse::GetAsyncKeyState;
        if !free_pointer() || [16, 17, 18, 91, 92].iter().any(|&k| unsafe { GetAsyncKeyState(k) < 0 }) {
            return None;
        }
        ready()?;
        let sent = s.post(&[
            Event::KeyDown { key: "backspace".into() },
            Event::KeyUp { key: "backspace".into() },
        ]);
        Some(if sent.is_some() { 1 } else { -2 })
    };
    // A terminal revision needs no retained selection. Choose the smallest
    // proven range before choosing how to deliver it. The planner supplies
    // neither raw offsets nor a general-purpose deletion key.
    if active_range && !q.select_result && addition.is_none() && q.item.is_none()
        && let Some(result) = q.replacement.as_deref()
        && !result.contains(['\r', '\n', '\u{2028}', '\u{2029}'])
        && !original[left..right].contains(['\r', '\n', '\u{2028}', '\u{2029}'])
    {
        let receipt = revise_document(
            &original, (left, right), result,
            |start, end, change| {
                let hit = if start == end {
                    indexed_item(&pattern, &original, start, end)?
                } else {
                    span(&pattern, &original, start, end)?
                };
                focused()?;
                if content(&pattern)? != original { return None; }
                unsafe { hit.Select() }.ok()?;
                for _ in probes(180) {
                    focused()?;
                    if selected(&pattern, &hit).is_some() { break; }
                }
                let ready = || {
                    focused()?;
                    selected(&pattern, &hit)?;
                    // Rich text providers can round endpoints to word or
                    // paragraph boundaries. Prove the actual selected delta.
                    let live = unsafe { pattern.GetSelection().ok()?.GetElement(0).ok()? };
                    let prefix = unsafe { pattern.DocumentRange().ok()? };
                    unsafe { prefix.MoveEndpointByRange(END, &live, START) }.ok()?;
                    (unsafe { prefix.GetText(32769).ok()? }.to_string() == original[..start]
                        && unsafe { live.GetText(32769).ok()? }.to_string() == original[start..end]
                        && content(&pattern)? == original).then_some(())
                };
                submit_once(insert_line(s, &f.element, Some(change), ready), || {
                    // A provider without native replacement can use the same
                    // scoped selection. Never type the unchanged part again.
                    if change.is_empty() {
                        if start == end { return None; }
                        erase(&ready)?;
                    } else {
                        ready()?;
                        // Partial input is possible even on failure. Only
                        // a fresh read below can decide the outcome.
                        let _ = type_once(change);
                    }
                    Some(())
                })
            },
            || {
                let fresh = revised_editor(s, &a, f)?;
                Some(((), content(&fresh)?))
            },
        );
        // A failed precondition is distinct from an unconfirmed write.
        return Some(receipt.unwrap_or(-12));
    }
    let range = if addition.is_some() {
        indexed_item(&pattern, &original, left, right)?
    } else {
        span(&pattern, &original, left, right)
            .or_else(|| q.item.and_then(|_| joined_item(&pattern, &original, left, right)))?
    };
    if q.replacement.is_none() && (q.style.is_some() || q.font.is_some()) && requested_format(&range, q) == Some(true) {
        return Some(1);
    }
    if content(&pattern)? != original || !s.current() {
        return None;
    }
    unsafe { range.Select() }.ok()?;
    for _ in probes(180) {
        focused()?;
        if selected(&pattern, &range).is_some() {
            break;
        }
    }
    selected(&pattern, &range)?;
    focused()?;
    if content(&pattern)? != original {
        return None;
    }
    if let Some(insert) = addition.as_ref().or(q.replacement.as_ref()) {
        let expected = format!("{}{}{}", &original[..left], insert, &original[right..]);
        if expected == original {
            // The range is already selected and verified above.
            return Some(if q.select_result { lines(&original[..left]).chars().count() as i32 + 1 } else { 1 });
        }
        if q.select_result {
            // Both paths must still see the same original range. The native
            // capability probe returns 0 before it calls its readiness check.
            let ready = || {
                focused()?;
                selected(&pattern, &range)?;
                (content(&pattern)? == original).then_some(())
            };
            return write_and_retain(
                &original, (left, right), insert,
                || insert_line(s, &f.element, Some(insert), ready),
                || { ready()?; type_once(insert) },
                || {
                    let fresh = revised_editor(s, &a, f)?;
                    let text = content(&fresh)?;
                    Some((fresh, text))
                },
                |p, current, start, end| retain_result(s, &a, f, p, current, start, end),
            );
        }
        let multiline = addition.is_none() && insert.contains('\n');
        if addition.is_some() || multiline {
            // Multiline data must go through a native multiline edit control,
            // never through key events that can send a message or submit a form.
            let text = if multiline { line_text(insert)? } else { insert.to_owned() };
            let result = insert_line(s, &f.element, Some(&text), || {
                focused()?;
                selected(&pattern, &range)?;
                (content(&pattern)? == original &&
                 (multiline || unsafe { range.GetText(1).ok()? }.is_empty())).then_some(())
            })?;
            if result != 1 { return Some(result); }
        } else if insert.is_empty() {
            let status = erase(&|| { selected(&pattern, &range)?; focused() })?;
            if status != 1 { return Some(status); }
        } else {
            type_once(insert)?;
        }
        for _ in probes(330) {
            focused()?;
            // Chromium can make a space adjacent to an inline edit
            // nonbreaking. Compare visible text without changing the DOM.
            let normalized = |s: &str| s.replace('\u{a0}', " ").replace("\r\n", "\n").replace('\r', "\n");
            if normalized(&content(&pattern)?) == normalized(&expected) {
                return Some(1);
            }
        }
        return Some(-2);
    } else if let Some(font) = &q.font {
        // A font is a visible, uniquely named control, never a key sequence.
        let mut option = font_control(s, &a, &root, font);
        if option.is_none() {
            stage(Stage::Picker);
            if let Some(menu) = font_control(s, &a, &root, "Font") {
                selected(&pattern, &range)?;
                focused()?;
                stage(Stage::Opening);
                activate_font_control(s, &a, &menu, "Font", true)?;
                stage(Stage::Options);
                for _ in probes(315) {
                    if !s.current() {
                        return None;
                    }
                    option = font_control(s, &a, &root, font);
                    if option.is_some() {
                        break;
                    }
                }
            }
        }
        let Some(control) = option else { return Some(-3) };
        selected(&pattern, &range)?;
        if !readable(s, f) || content(&pattern)? != original {
            return None;
        }
        focus(&a, false)?;
        stage(Stage::Applying);
        activate_font_control(s, &a, &control, font, false)?;
        stage(Stage::Verify);
    } else if let Some(style) = &q.style {
        // Never blindly toggle a mixed or unreadable attribute.
        if requested_format(&range, q) != Some(false) {
            return None;
        }
        let shortcut = match style.as_str() {
            "bold" => "ctrl+b",
            "italic" => "ctrl+i",
            "underline" => "ctrl+u",
            _ => return None,
        };
        selected(&pattern, &range)?;
        focused()?;
        s.post(&chord(shortcut)?)?;
    } else {
        return Some(1);
    }
    for _ in probes(420) {
        if !readable(s, f) || content(&pattern)? != original {
            return Some(-2);
        }
        if let Some(fresh) = span(&pattern, &original, left, right)
            && requested_format(&fresh, q) == Some(true)
        {
            return Some(1);
        }
    }
    Some(-2)
}

/// Resolve a local post-edit prediction with the exact selector used by apply_range.
/// Returns a packed half-open pair of UTF-8 byte offsets, or zero for no unique range.
/// This read-only operation has no window, selection, or input capabilities.
///
/// # Safety
/// Both pointers must be readable for their respective byte lengths until return.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ff_replacement_span(doc: *const u8, len: usize, buf: *const u8, n: usize) -> u64 {
    if doc.is_null() || buf.is_null() || !(1..=32768).contains(&len) || !(1..=16384).contains(&n) {
        return 0;
    }
    let Ok(source) = std::str::from_utf8(unsafe { std::slice::from_raw_parts(doc, len) }) else {
        return 0;
    };
    let Ok(q) = serde_json::from_slice::<Request>(unsafe { std::slice::from_raw_parts(buf, n) }) else {
        return 0;
    };
    // A local contraction must first resolve the outer passage without
    // fabricating a replacement. Only pure, scoped editor selectors qualify.
    let lookup = q.field.eq_ignore_ascii_case("active editor")
        && (q.replacement.is_none() || q.replacement.as_deref() == Some("") && q.item.is_none() && !q.select_result)
        && q.style.is_none() && q.font.is_none() && q.distinct_fonts.is_none()
        && q.scope.is_none() && q.unit.is_none();
    if (!q.select_result && !lookup) || !valid_request(&q) {
        return 0;
    }
    match locate(source, &q) {
        Some((l, r)) if l < r && source.get(l..r).is_some() => ((l as u64) << 32) | r as u64,
        _ => 0,
    }
}

/// # Safety
/// The caller owns a live selection and the UTF-8 request buffer until return.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ff_edit(s: *mut Selection, buf: *const u8, n: usize) -> i32 {
    font_menu::begin();
    if !init() || s.is_null() || buf.is_null() || !(1..=16384).contains(&n) {
        return -1;
    }
    let data = unsafe { std::slice::from_raw_parts(buf, n) };
    let target = unsafe { &mut *s };
    let Some(bounds) = target.bounds() else { return -1 };
    if target.rect == [0; 4] {
        target.rect = bounds;
    }
    let Ok(request) = serde_json::from_slice::<Request>(data) else {
        return serde_json::from_slice::<Caret>(data).ok().and_then(|q| insert_at_caret(target, q)).unwrap_or(-1);
    };
    let result = apply_range(target, &request).unwrap_or(-1);
    if result > 0 && (request.font.is_some() || request.distinct_fonts.is_some()) {
        stage(Stage::Verified);
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    use font_menu::font_label;
    #[test]
    fn retained_edit_read_probe_never_accepts_input_or_revision() {
        let probe = |spec| serde_json::from_str::<Caret>(spec).unwrap().document_probe();
        assert!(probe(r#"{"op":"probe_document","child":3}"#));
        assert!(!probe(r#"{"op":"probe_document","child":3,"text":"X"}"#));
        assert!(!probe(r#"{"op":"probe_document","child":3,"revision":{"before":"","target":"Y","after":"","selection":true}}"#));
        assert!(!probe(r#"{"op":"insert_caret","child":3}"#));
    }

    #[test]
    fn retained_edit_prediction_uses_native_selector_and_utf8_offsets() {
        let source = "Lac 🌿\n\n  Été bleu  \nÉté bleu";
        let span = |q: &str| unsafe {
            ff_replacement_span(source.as_ptr(), source.len(), q.as_ptr(), q.len())
        };
        let range = span(r#"{"op":"edit","field":"active editor","line":2,"replacement":"Mer","select_result":true}"#);
        assert_eq!(span(r#"{"op":"edit","field":"active editor","line":2}"#), range);
        assert_eq!(span(r#"{"op":"edit","field":"active editor","scope":"all"}"#), 0);
        assert_eq!(span(r#"{"op":"edit","field":"another","line":2}"#), 0);
        let left = (range >> 32) as usize;
        let right = range as u32 as usize;
        assert_eq!(left, source.find("Été").unwrap());
        assert_eq!(source.get(left..right), Some("Été bleu"));
        assert_eq!(span(r#"{"op":"edit","field":"active editor","text":"Été","replacement":"Mer","select_result":true}"#), 0);
        assert_eq!(span(r#"{"op":"edit","field":"active editor","line":2,"replacement":"Mer"}"#), 0);
        assert_eq!(span(r#"{"op":"edit","field":"active editor","line":2,"replacement":"","select_result":true}"#), 0);
    }

    #[test]
    fn document_revision_limits_changes_to_the_requested_passage() {
        let original = "Δelta!\r\n  Δelta!  \r\nΔelta!";
        let request = Request { op:"edit".into(), field:"active editor".into(), line:Some(2),
            replacement:Some("Δelta".into()), ..Default::default() };
        let bounds = locate(original,&request).unwrap();
        assert_eq!(&original[bounds.0..bounds.1], "Δelta!");
        for (text, old, replacement) in [
            ("Δelta", "!", ""), ("Δelta!?", "", "?"), ("Δe🌊ta!", "l", "🌊"),
            ("Δelta!", "", ""), ("Field", "Δelta!", "Field"), ("", "Δelta!", ""),
        ] {
            let (start,end,insert) = edit_delta(original,bounds,text).unwrap();
            assert_eq!((&original[start..end],insert), (old,replacement));
            assert_eq!(format!("{}{}{}", &original[..start], insert, &original[end..]),
                format!("Δelta!\r\n  {text}  \r\nΔelta!"));
        }
        assert_eq!(edit_delta("🌺",(0,4),"🌸"), Some((0,4,"🌸")));
        assert_eq!(edit_delta("abc",(0,3),"abcabc"), Some((3,3,"abc")));
        assert!(edit_delta("あ",(0,1),"x").is_none());
    }

    #[test]
    fn document_revision_verifies_neighbors_after_one_change_without_retyping() {
        let original = "Atlas!\r\nAtlas!\r\nText";
        let bounds = (8,14);
        for native in [1, -2, 0] {
            let (mut writes, mut typed, mut reads) = (0, 0, 0);
            let receipt = revise_document(original, bounds, "Atlas", |left, right, value| {
                assert_eq!((left, right, value), (13, 14, ""));
                if native != 0 { writes += 1; }
                submit_once(Some(native), || { typed += 1; Some(()) })
            }, || {
                reads += 1;
                Some(((), if reads == 1 { original } else { "Atlas!\nAtlas\nText" }.to_owned()))
            });
            assert_eq!((writes + typed, reads, receipt), (1, 2, Some(1)));
            assert_eq!(typed, i32::from(native == 0));
        }
        for (text, expected) in [(original, Some(1)), ("Different", None)] {
            assert_eq!(revise_document(original, bounds, "Atlas!", |_,_,_| panic!(),
                || Some(((), text.to_owned()))), expected);
        }
        assert_eq!(revise_document(original, bounds, "Atlas", |_,_,_| submit_once(None, || panic!()), || panic!()), None);
        assert_eq!(revise_document(original, bounds, "Atlas", |_,_,_| Some(()), || None), Some(-11));
        assert_eq!(revise_document(original, bounds, "Atlas", |_,_,_| Some(()),
            || Some(((), "Atlas!\nAtlas\nChanged".to_owned()))), Some(-2));
    }

    #[test]
    fn retained_edit_prefers_atomic_range_and_recovers_late_receipts() {
        let source = "River 🌿\r\nTemporary River\r\nRiver";
        let q = Request { op: "edit".into(), field: "active editor".into(), line: Some(2),
            replacement: Some("River".into()), select_result: true, ..Default::default() };
        let bounds = locate(source, &q).unwrap();
        assert!(valid_request(&q));
        for status in [1, -2, 0] {
            let (mut writes, mut typed, mut reads, mut selections) = (0, 0, 0, 0);
            let actual = write_and_retain(
                source, bounds, "River",
                || { if status != 0 { writes += 1; } Some(status) },
                || { typed += 1; Some(()) },
                || {
                    reads += 1;
                    let text = if reads == 1 { source } else { "River 🌿\nRiver\nRiver" };
                    Some((reads, text.to_owned()))
                },
                |generation, text, start, end| {
                    assert_eq!(*generation, 2);
                    assert_eq!(&text[..start], "River 🌿\n");
                    assert_eq!(&text[start..end], "River");
                    assert_eq!(&text[end..], "\nRiver");
                    selections += 1;
                    Some(())
                },
            );
            assert_eq!(actual, Some(9));
            assert_eq!(writes + typed, 1);
            assert_eq!(typed, i32::from(status == 0));
            assert_eq!(selections, 1);
        }
    }

    #[test]
    fn retained_edit_rejects_interruption_or_drift_after_dispatch() {
        for state in ["revoked", "changed", "selection_lost", "unavailable"] {
            let (mut reads, mut selections) = (0, 0);
            let result = write_and_retain(
                "Copper\r\nMaple", (0, 6), "Maple",
                || (state != "unavailable").then_some(-2),
                || panic!("never replay a possible edit"),
                || {
                    reads += 1;
                    match state {
                        "revoked" => None,
                        "changed" => Some(((), "Maple\nDifferent".into())),
                        "selection_lost" => Some(((), "Maple\nMaple".into())),
                        _ => panic!("no write allowed"),
                    }
                },
                |_, _, _, _| { selections += 1; None },
            );
            assert_eq!(result, match state {
                "revoked" => Some(-11),
                "changed" => Some(-2),
                "selection_lost" => Some(-10),
                _ => None,
            });
            assert_eq!(selections, i32::from(state == "selection_lost"));
            assert_eq!(reads == 0, state == "unavailable");
        }
    }

    #[test]
    fn retained_edit_range_follows_replacement_without_redirecting() {
        let mut q = Request { op:"edit".into(), field:"active editor".into(), line:Some(2),
            replacement:Some("Juniper".into()), select_result:true, ..Default::default() };
        let source = "Juniper 🌿\r\nOld label\r\nJuniper";
        let (first,last) = locate(source, &q).unwrap();
        assert!(valid_request(&q));
        let next = "Juniper 🌿\nJuniper\nJuniper";
        let (start,end,receipt) = result_span(next,source,first,last,"Juniper").unwrap();
        assert_eq!(&next[start..end],"Juniper");
        assert_eq!(&next[..start],"Juniper 🌿\n");
        assert_eq!(receipt,11);
        assert!(result_span("Juniper 🌿\nJuniper\nChanged",source,first,last,"Juniper").is_none());
        assert!(result_span(next,source,first,last,"Different").is_none());
        for bad in ["", " ", "A\nB"] {
            q.replacement=Some(bad.into());
            assert!(!valid_request(&q));
        }
        q.replacement=Some("new".into());
        q.field="Other".into();
        assert!(!valid_request(&q));
    }

    #[test]
    fn revision_preserves_neighbors_across_line_endings_and_unicode() {
        let mut q = Revision { before:"a\n".into(), target:"é\nb".into(), after:"\nZ".into(), selection:true };
        assert_eq!(revision_span("a\r\né\rb\r\nZ", &q), Some((3,7)));
        assert_eq!(revision_span("a\né\nb\nZ", &q), Some((2,6)));
        assert_eq!(revision_span("a\né\nb\nX", &q), None);
        q.before.clear();
        q.after.clear();
        assert_eq!(revision_span("é\r\nb", &q), Some((0,5)));
        q.target.clear();
        assert_eq!(revision_span("", &q), None);
    }
    #[test]
    fn multiline_text_is_data_only_and_requires_an_explicit_range() {
        assert_eq!(line_text("\n").as_deref(), Some("\r\n"));
        assert_eq!(line_text("a\n\nb").as_deref(), Some("a\r\n\r\nb"));
        assert_eq!(line_text("\n\nnew").as_deref(), Some("\r\n\r\nnew"));
        assert_eq!(line_text("new\n").as_deref(), Some("new\r\n"));
        let mut q = Request { op:"edit".into(), field:"active editor".into(), line:Some(1),
            replacement:Some("Title\n\nText".into()), ..Default::default() };
        assert!(valid_request(&q));
        q.field="Other field".into();
        assert!(!valid_request(&q));
        q.field="active editor".into();
        q.line=None;
        assert!(!valid_request(&q));
        for bad in ["", "x", "\n\n", "a\r\nb", "x\n\tz", "a\n\0b", "a\n\u{202e}b"] {
            assert!(line_text(bad).is_none());
        }
        assert!(serde_json::from_str::<Caret>(r#"{"op":"insert_caret","child":1,"scope":"all"}"#).is_err());
    }
    #[test]
    fn range_contract_scopes_phrases_and_refuses_retargeting() {
        let mut q = Request { op: "edit".into(), field: "active editor".into(), paragraph: Some(2),
            text: Some("red".into()), replacement: Some("blue".into()), ..Default::default() };
        for sep in ["\n","\r\n","\r"] {
            let s = ["red 🐙","detail","","red second","red third"].join(sep);
            assert!(valid_request(&q));
            assert_eq!(locate(&s, &q), None);
            q.occurrence = Some(2);
            assert_eq!(locate(&s, &q).unwrap().0, s.rfind("red").unwrap());
            q.occurrence = None;
        }
        q.line = Some(2);
        assert!(!valid_request(&q));
        q.paragraph = None;
        assert_eq!(locate("red\nred", &q), Some((4,7)));
        assert!(locate("red\nanother", &q).is_none());
        q.line = None;
        q.word = Some(3);
        q.text = None;
        assert!(valid_request(&q));
        let s = "1. 🐙 café (blue!), done.";
        let (l,r) = locate(s,&q).unwrap();
        assert_eq!(&s[l..r],"blue");
        q.word = Some(0);
        assert!(!valid_request(&q));
        q.word = Some(1);
        q.scope = Some("all".to_string());
        assert!(!valid_request(&q));
    }

    #[test]
    fn periodic_style_is_exclusive_and_bounded() {
        let mut q = Request { op: "edit".into(), field: "Document".into(), unit: Some("items".into()),
            first: Some(1), stride: Some(2), style: Some("bold".into()), state: Some("on".into()),
            ..Default::default() };
        assert!(valid_request(&q));
        q.distinct_fonts = Some("items".into());
        assert!(!valid_request(&q));
        q.distinct_fonts = None;
        q.stride = Some(0);
        assert!(!valid_request(&q));
        q.stride = Some(2);
        q.replacement = Some(String::new());
        assert!(!valid_request(&q));
    }
    #[test]
    fn item_insertion_requires_a_gap_and_keeps_existing_text() {
        let text = "Agenda:\r\n\r\n1. One\r\n2. Two\r\n4. Four\r\n5. Last\r\n--\r\nFooter";
        let (at, line) = passages::insertion(text, 3, "3. Three 🐙").unwrap();
        let result = format!("{}{}{}", &text[..at], line, &text[at..]);
        assert_eq!(result, text.replace("4. Four", "3. Three 🐙\r\n4. Four"));
        assert!(passages::insertion(&result, 3, "Another").is_none());
        assert!(passages::insertion(text, 3, "2. Wrong").is_none());
        assert!(passages::insertion(text, 3, "a\nb").is_none());
        assert_eq!(passages::insertion("• One\n• Two", 2, "Middle"), Some((8, "• Middle\n".into())));
        assert_eq!(passages::insertion("One\n\nTwo", 3, "Last"), Some((8, "\n\nLast".into())));
        let mut q = Request { op: "edit".into(), field: "active editor".into(), insert_item: Some(3),
            replacement: Some("new".into()), ..Default::default() };
        assert!(valid_request(&q));
        q.item = Some(1);
        assert!(!valid_request(&q));
    }

    #[test]
    fn phrase_in_entry_respects_numbering_and_local_occurrences() {
        let source = "1. small oak\r\n3. tall oak or oak\r\n4. tall oak";
        let mut q = Request {
            op: "edit".into(), field: "Notes".into(), text: Some("oak".into()),
            item: Some(3), replacement: Some("pine".into()), ..Default::default()
        };
        assert!(valid_request(&q));
        assert!(locate(source, &q).is_none());
        q.occurrence = Some(2);
        let (l,r) = locate(source, &q).unwrap();
        assert_eq!(format!("{}pine{}", &source[..l], &source[r..]), "1. small oak\r\n3. tall oak or pine\r\n4. tall oak");
        q.item = Some(2);
        q.occurrence = None;
        assert!(locate(source, &q).is_none());
        q.item = Some(4);
        q.text = Some("small".into());
        assert!(locate(source, &q).is_none());
        q.line = Some(1);
        assert!(!valid_request(&q));
    }

    #[test]
    fn eighth_item_preserves_neighbors_and_unicode_across_provider_units() {
        let q = Request {
            op: "edit".into(),
            field: "active editor".into(),
            item: Some(8),
            replacement: Some(String::new()),
            ..Default::default()
        };
        assert_eq!(unit_counts("abc"), vec![3]);
        assert_eq!(unit_counts("A🐙\r\nB"), vec![4, 5, 6]);
        assert_eq!(unit_counts(""), vec![0]);
        for sep in ["\n", "\r\n", "\r"] {
            let mut lines = (1..=10).map(|n| format!("{n}. A question? 🐙 A reply.")).collect::<Vec<_>>();
            let source = lines.join(sep);
            let (a, b) = locate(&source, &q).unwrap();
            assert_eq!(source[a..b].trim_end(), lines.remove(7));
            assert_eq!(format!("{}{}", &source[..a], &source[b..]), lines.join(sep));
        }
    }
    #[test]
    fn repeated_item_edits_keep_numbered_pairs_together_across_blank_paragraphs() {
        let mut source = (1..=6).map(|n| format!("{n}. Prompt?\r\n\r\nAnswer {n}.")).collect::<Vec<_>>().join("\r\n\r\n");
        for item in [2, 5, 3] {
            let q = Request {
                op: "edit".into(),
                field: "active editor".into(),
                item: Some(item),
                replacement: Some(String::new()),
                ..Default::default()
            };
            let (a, b) = locate(&source, &q).unwrap();
            assert_eq!(source[a..b].trim(), format!("{item}. Prompt?\r\n\r\nAnswer {item}."));
            source.replace_range(a..b, "");
            assert!(locate(&source, &q).is_none());
        }
    }
    #[test]
    fn repeated_item_edits_keep_unnumbered_pairs_together() {
        for sep in ["\n", "\r\n", "\r\n\r\n"] {
            let mut rows: Vec<_> = (1..=6).map(|n| format!("Prompt {n}?{sep}Answer {n}.")).collect();
            let mut source = rows.join(sep);
            for item in [5, 3, 1] {
                let q = Request {
                    op: "edit".into(),
                    field: "active editor".into(),
                    item: Some(item),
                    replacement: Some(String::new()),
                    ..Default::default()
                };
                let (a, b) = locate(&source, &q).unwrap();
                assert_eq!(source[a..b].trim(), rows.remove(item - 1));
                source.replace_range(a..b, "");
                assert_eq!(source.split_whitespace().collect::<Vec<_>>(),
                    rows.join(sep).split_whitespace().collect::<Vec<_>>());
            }
        }
    }
    #[test]
    fn repeated_item_removals_follow_visible_numbers_and_preserve_neighbors() {
        let mut q = Request {
            op: "edit".into(),
            field: "active editor".into(),
            replacement: Some(String::new()),
            ..Default::default()
        };
        let mut remaining: Vec<_> = (1..=10).map(|n| format!("{n}. Row 🐙 {n}\r\nReply.")).collect();
        let mut text = remaining.join("\r\n");
        for n in [9, 3, 8, 1, 10] {
            q.item = Some(n);
            let (a, b) = locate(&text, &q).unwrap();
            text.replace_range(a..b, "");
            remaining.retain(|row| !row.starts_with(&format!("{n}. ")));
            assert_eq!(text.trim_end(), remaining.join("\r\n"));
            assert!(locate(&text, &q).is_none());
        }
        q.item = Some(2);
        for bad in ["1. A\n2. B\n2. C", "3. A\n2. B", "1. A\n• B\n2. C"] {
            assert!(locate(bad, &q).is_none());
        }
    }
    #[test]
    fn removing_one_item_keeps_other_lines_and_signatures() {
        let mut q = Request {
            op: "edit".into(),
            field: "active editor".into(),
            item: Some(3),
            replacement: Some(String::new()),
            ..Default::default()
        };
        assert!(valid_request(&q));
        for sep in ["\n", "\r\n", "\r"] {
            let source = [
                "Hello,",
                "",
                "Notes:",
                "1. First? Yes.",
                "2. Second.",
                "3. Third?",
                "Answer. 🐙",
                "4. Fourth.",
                "5. Fifth.",
                "",
                "--",
                "Signature",
            ]
            .join(sep);
            let (a, b) = locate(&source, &q).unwrap();
            assert_eq!(
                format!("{}{}", &source[..a], &source[b..]),
                [
                    "Hello,",
                    "",
                    "Notes:",
                    "1. First? Yes.",
                    "2. Second.",
                    "4. Fourth.",
                    "5. Fifth.",
                    "",
                    "--",
                    "Signature"
                ]
                .join(sep)
            );
        }
        assert!(locate("1. One\n2. Two", &q).is_none());
        assert!(locate("1. One\n2. Two\n5. Other", &q).is_none());
        q.sentence = Some(3);
        assert!(!valid_request(&q));
        q.sentence = None;
        q.scope = Some("all".into());
        assert!(!valid_request(&q));
        q.item = None;
        assert!(!valid_request(&q));
        q.scope = None;
        q.text = Some("exact phrase".into());
        assert!(valid_request(&q));
        assert!(locate("exact phrase, exact phrase", &q).is_none());
    }
    #[test]
    fn terminal_selection_must_match_the_exact_suffix() {
        let s = "Café. Sent.";
        let offset = "Café. ".len();
        assert!(same_tail(s, offset, "Sent.", "Sent."));
        assert!(!same_tail(s, offset, "Sent.", "Sent"));
        assert!(!same_tail(s, offset, "Sent", "Sent"));
        assert!(!same_tail(s, offset, "Sent.", "Sent.\r"));
        assert!(!same_tail(s, s.len(), "", ""));
        assert!(!same_tail("Yes. Yes.", 0, "Yes.", "Yes."));
    }
    #[test]
    fn a_grouped_request_can_never_replace_or_expand_text() {
        let good = serde_json::json!({"op":"edit","field":"active editor","distinct_fonts":"items","count":3});
        assert!(valid_request(&serde_json::from_value(good.clone()).unwrap()));
        for (key, value) in [
            ("scope", "all"),
            ("text", "body"),
            ("replacement", "new"),
            ("style", "bold"),
            ("font", "Arial"),
            ("distinct_fonts", "all"),
        ] {
            let mut bad = good.clone();
            bad[key] = value.into();
            assert!(!valid_request(&serde_json::from_value(bad).unwrap()));
        }
    }
    #[test]
    fn explicit_whole_field_excludes_replacement_and_mixed_ranges() {
        let mut req = Request {
            op: "edit".into(),
            field: "Notes".into(),
            scope: Some("all".into()),
            style: Some("italic".into()),
            state: Some("on".into()),
            ..Default::default()
        };
        let body = "First line.\r\nSecond café ☕";
        assert!(valid_request(&req));
        assert_eq!(locate(body, &req), Some((0, body.len())));
        assert_eq!(locate("  \r\n", &req), None);
        req.sentence = Some(1);
        assert!(!valid_request(&req));
        req.sentence = None;
        req.text = Some("First".into());
        assert!(!valid_request(&req));
        req.text = None;
        req.style = None;
        req.state = None;
        assert!(valid_request(&req));
        req.replacement = Some("New text".into());
        assert!(!valid_request(&req));
    }
    #[test]
    fn formatted_captions_are_not_specific_to_one_editor() {
        for caption in [
            "Font family (Alt+F)",
            "Font: Georgia",
            "Font name – Verdana",
            "Font\u{a0}(Ctrl+Shift+F)",
            "Font Family",
            "Typeface",
        ] {
            assert!(font_label(caption, "Font"), "{caption}");
        }
        for caption in ["Font size", "Font color", "Install font", "Font: Change settings"] {
            assert!(!font_label(caption, "Font"));
        }
        assert!(font_label("Georgia (selected)", "Georgia"));
        assert!(!font_label("Georgia Pro", "Georgia"));
    }
    #[test]
    fn formatting_is_case_tolerant_only_for_one_match() {
        let mut q = Request {
            text: Some("sample".into()),
            ..Default::default()
        };
        assert_eq!(locate("Sample", &q), Some((0, 6)));
        assert_eq!(locate("Sample SAMPLE", &q), None);
        q.replacement = Some("New".into());
        assert_eq!(locate("Sample", &q), None);
        assert!(font_label("Font \u{202a}(Ctrl-Shift-5, Ctrl-Shift-6)\u{202c}", "Font"));
        assert!(!font_label("Font Size", "Font"));
    }
    #[test]
    fn only_the_requested_occurrence() {
        let s = "Hello. Same. Same. Done!";
        let mut q = Request {
            text: Some("Same.".into()),
            ..Default::default()
        };
        assert_eq!(locate(s, &q), None);
        q.occurrence = Some(2);
        assert_eq!(locate(s, &q), Some((13, 18)));
        q.occurrence = Some(3);
        assert_eq!(locate(s, &q), None);
    }
    #[test]
    fn ordinal_boundaries() {
        let s = "  Dr. Gray paid 2.75.  Café time!\r\nNext line";
        for (i, expected) in ["Dr. Gray paid 2.75.", "Café time!", "Next line"].iter().enumerate() {
            let (l, r) = sentence(s, i + 1).unwrap();
            assert_eq!(&s[l..r], *expected);
        }
        assert_eq!(sentence(s, 4), None);
    }
}
