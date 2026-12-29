//! Local UI Automation adapter. A font must be both a known family and a
//! newly exposed choice of the uniquely identified foreground font menu.
use super::*;
use passages::{Span, Surface};
use std::collections::HashSet;
use windows::Win32::{
    Foundation::LPARAM,
    Graphics::Gdi::{DEFAULT_CHARSET, EnumFontFamiliesExW, GetDC, LOGFONTW, ReleaseDC, TEXTMETRICW},
};

pub(super) fn installed() -> &'static HashSet<String> {
    static FACES: std::sync::OnceLock<HashSet<String>> = std::sync::OnceLock::new();
    FACES.get_or_init(installed_fonts)
}
fn installed_fonts() -> HashSet<String> {
    unsafe extern "system" fn record(font: *const LOGFONTW, _: *const TEXTMETRICW, _: u32, data: LPARAM) -> i32 {
        // EnumFontFamiliesExW calls us synchronously with a LOGFONTW and
        // the pointer borrowed from the call below.
        let raw = unsafe { &(*font).lfFaceName };
        let len = raw.iter().position(|&n| n == 0).unwrap_or(raw.len());
        if let Ok(name) = String::from_utf16(&raw[..len]) {
            unsafe { &mut *(data.0 as *mut HashSet<String>) }.insert(name.to_lowercase());
        }
        1
    }
    let mut names = HashSet::new();
    let request = LOGFONTW {
        lfCharSet: DEFAULT_CHARSET,
        ..Default::default()
    };
    unsafe {
        let dc = GetDC(None);
        if !dc.0.is_null() {
            EnumFontFamiliesExW(
                dc,
                &request,
                Some(record),
                LPARAM(std::ptr::addr_of_mut!(names) as isize),
                0,
            );
            ReleaseDC(None, dc);
        }
    }
    names
}

struct Editor<'a> {
    s: &'a Selection,
    a: &'a IUIAutomation,
    root: &'a IUIAutomationElement,
    field: &'a Field,
    pattern: IUIAutomationTextPattern,
    original: String,
    needed: usize,
}

// A lazily populated menu may publish aliases first. Never treat its
// first two rows as the complete palette for a longer request.
fn enough_faces(labels: &[String], needed: usize) -> bool {
    labels.len() >= needed && labels.iter().map(|v| passages::family(v)).collect::<HashSet<_>>().len() >= needed
}

impl Editor<'_> {
    fn valid(&self) -> Option<()> {
        (readable(self.s, self.field) && content(&self.pattern)? == self.original).then_some(())
    }
    fn range(&self, (l, r): Span) -> Option<IUIAutomationTextRange> {
        self.valid()?;
        span(&self.pattern, &self.original, l, r)
    }
    fn focused(&self) -> Option<()> {
        self.valid()?;
        unsafe {
            self.a
                .CompareElements(&self.a.GetFocusedElement().ok()?, &self.field.element)
                .ok()?
                .as_bool()
                .then_some(())
        }
    }
    fn menu(&self) -> Option<IUIAutomationElement> {
        font_control(self.s, self.a, self.root, "Font")
    }
    fn select(&self, target: Span) -> Option<()> {
        stage(Stage::Selection);
        self.valid()?;
        unsafe { self.field.element.SetFocus() }.ok()?;
        for _ in probes(150) {
            if self.focused().is_some() {
                break;
            }
        }
        self.focused()?;
        let r = self.range(target)?;
        unsafe { r.Select() }.ok()?;
        for _ in probes(180) {
            self.focused()?;
            if selected(&self.pattern, &r).is_some() {
                return Some(());
            }
        }
        None
    }
    fn open(&self, target: Span, menu: &IUIAutomationElement) -> Option<()> {
        stage(Stage::Opening);
        self.focused()?;
        selected(&self.pattern, &self.range(target)?)?;
        activate_font_control(self.s, self.a, menu, "Font", true)
    }
    fn visible_choices(&self) -> Option<Vec<String>> {
        self.valid()?;
        font_menu::choices(self.s, self.a, self.root, installed())
    }
}

impl Surface for Editor<'_> {
    fn read(&self, target: Span) -> Option<String> {
        let range = self.range(target)?;
        let value = unsafe { range.GetAttributeValue(UIA_FontNameAttributeId) }.ok()?;
        // Mixed attributes cannot verify a uniform font on final readback.
        Some(BSTR::try_from(&value).map(|x| x.to_string()).unwrap_or_default())
    }
    fn options(&self, first: Span) -> Option<Vec<String>> {
        self.select(first)?;
        stage(Stage::Picker);
        let menu = if let Some(menu) = self.menu() {
            menu
        } else {
            show_formatting(self.s, self.a, self.root)?;
            let mut found = None;
            for _ in probes(315) {
                self.valid()?;
                found = self.menu();
                if found.is_some() {
                    break;
                }
            }
            self.select(first)?;
            stage(Stage::Picker);
            found?
        };
        let before = self.visible_choices()?;
        let already_open = font_menu::expanded(&menu);
        if already_open && enough_faces(&before, self.needed) {
            selected(&self.pattern, &self.range(first)?)?;
            stage(Stage::Palette);
            return Some(before);
        }
        if !already_open {
            self.open(first, &menu)?;
        }
        stage(Stage::Options);
        let mut available = 0;
        for _ in probes(320) {
            let mut after = self.visible_choices()?;
            if !already_open {
                after.retain(|label| !before.contains(label));
            }
            available = after.len();
            if enough_faces(&after, self.needed) {
                after.sort_by_key(|label| label.to_lowercase() != passages::family(label));
                stage(Stage::Palette);
                return Some(after);
            }
        }
        if available > 0 {
            stage(Stage::Palette);
        }
        self.close_menu();
        None
    }
    fn close_menu(&self) {
        if self.valid().is_some() {
            // Restore the editor's focus, never send an Escape keystroke.
            let _ = unsafe { self.field.element.SetFocus() };
        }
    }
    fn apply(&self, target: Span, name: &str, menu_open: bool) -> Option<()> {
        if !menu_open {
            self.select(target)?;
            stage(Stage::Picker);
            self.open(target, &self.menu()?)?;
        }
        stage(Stage::Options);
        let mut choice = None;
        for _ in probes(315) {
            self.valid()?;
            if let Some(e) = font_control(self.s, self.a, self.root, name) {
                choice = Some(e);
                break;
            }
        }
        selected(&self.pattern, &self.range(target)?)?;
        focus(self.a, false)?;
        self.valid()?;
        let choice = choice?;
        stage(Stage::Applying);
        activate_font_control(self.s, self.a, &choice, name, false)?;
        stage(Stage::Verify);
        for _ in probes(420) {
            self.valid()?;
            if self
                .read(target)
                .is_some_and(|v| passages::family(&v) == passages::family(name))
            {
                return Some(());
            }
        }
        None
    }
}

fn target_index(active: bool, named: usize, matching: usize, focused: Option<usize>) -> Option<usize> {
    match (active, named, matching, focused) {
        (false, 1, 1, _) | (true, _, 1, _) => Some(0),
        (true, _, _, Some(i)) if i < matching => Some(i),
        _ => None,
    }
}

pub(super) fn format_passages(
    s: &Selection,
    a: &IUIAutomation,
    root: &IUIAutomationElement,
    fields: &[Field],
    want: &str,
    unit: &str,
    request: &Request,
) -> i32 {
    let active = want == "activeeditor";
    let mut candidates = Vec::new();
    let mut named = 0;
    let mut focused = None;
    for field in fields {
        if !active && key(&field.name) != want {
            continue;
        }
        if !readable(s, field) {
            return -1;
        }
        named += 1;
        stage(Stage::Split);
        let Ok(pattern) = (unsafe {
            field
                .element
                .GetCurrentPatternAs::<IUIAutomationTextPattern>(UIA_TextPatternId)
        }) else {
            continue;
        };
        let Some(original) = content(&pattern) else { continue };
        let Some(groups) = passages::ranges(&original, unit, None) else {
            continue;
        };
        if unsafe { field.element.CurrentHasKeyboardFocus() }.is_ok_and(|v| v.as_bool()) {
            if focused.is_some() {
                return 0;
            }
            focused = Some(candidates.len());
        }
        candidates.push((
            Editor {
                s,
                a,
                root,
                field,
                pattern,
                original,
                needed: groups.len(),
            },
            groups,
        ));
    }
    let Some(index) = target_index(active, named, candidates.len(), focused) else {
        return if named > 0 && candidates.is_empty() { -5 } else { 0 };
    };
    let (surface, groups) = &candidates[index];
    if request.count.is_some_and(|expected| expected != groups.len()) {
        return -5;
    }
    if !s.current() || inspect(&surface.field.element, true, false).is_none() {
        return -1;
    }
    stage(Stage::Read);
    if let (Some(first), Some(stride)) = (request.first, request.stride) {
        let shortcut = match request.style.as_deref() {
            Some("bold") => "ctrl+b",
            Some("italic") => "ctrl+i",
            Some("underline") => "ctrl+u",
            _ => return -5,
        };
        let read = |target| requested_format(&surface.range(target)?, request);
        return passages::style_pattern(groups, first, stride, read, |target| {
            surface.select(target)?;
            surface.focused()?;
            selected(&surface.pattern, &surface.range(target)?)?;
            if read(target)? { return Some(()); }
            s.post(&chord(shortcut)?)?;
            for _ in probes(420) {
                surface.focused()?;
                if read(target)==Some(true) { return Some(()); }
            }
            None
        });
    }
    passages::format(surface, groups)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn wait_for_the_full_palette_and_count_distinct_families() {
        let names = ["Sans Serif", "Arial", "Georgia", "Verdana"].map(str::to_owned);
        assert!(!enough_faces(&names[..2], 2));
        assert!(!enough_faces(&names[..3], 3));
        assert!(enough_faces(&names, 3));
    }
    #[test]
    fn installed_faces_come_from_windows() {
        assert!(installed().iter().any(|face| !face.is_empty() && allowed(face)));
    }
    #[test]
    fn ambiguous_editor_is_never_chosen_by_order() {
        assert_eq!(target_index(false, 2, 1, Some(0)), None);
        assert_eq!(target_index(true, 4, 2, None), None);
        assert_eq!(target_index(true, 4, 2, Some(1)), Some(1));
        assert_eq!(target_index(true, 4, 1, None), Some(0));
        assert_eq!(target_index(true, 0, 0, None), None);
    }
}
