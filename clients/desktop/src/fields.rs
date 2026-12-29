//! Foreground text fields. Inspection exposes labels and focus state, never values.
//! Compare requested edits locally and return a status, never the contents.
use super::*;
use serde::Deserialize;
use windows::core::BSTR;
#[path = "edit.rs"]
mod edit;
pub(in crate::window) use edit::select_unique;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Edit {
    label: String,
    text: String,
    identity: Option<u64>,
}

#[derive(Deserialize)]
#[serde(untagged, deny_unknown_fields)]
enum Request {
    Current(Vec<Edit>),
    Empty {
        empty_only: Vec<Edit>,
        #[serde(default)]
        verified: Vec<String>,
    },
    New {
        open: String,
        fields: Vec<Edit>,
    },
    Focused {
        focused: Edit,
        rect: [i32; 4],
    },
}

struct Field {
    name: String,
    element: IUIAutomationElement,
    pattern: Writable,
}

enum Writable {
    Standard(IUIAutomationValuePattern),
    NativeEdit(IUIAutomationLegacyIAccessiblePattern, IUIAutomationTextPattern),
}
impl Writable {
    fn writable(&self) -> bool {
        unsafe {
            match self {
                Self::Standard(p) => p.CurrentIsReadOnly().is_ok_and(|v| !v.as_bool()),
                // MSAA STATE_SYSTEM_READONLY, STATE_SYSTEM_PROTECTED, STATE_SYSTEM_UNAVAILABLE
                Self::NativeEdit(p, _) => p.CurrentState().is_ok_and(|state| state & (0x40 | 0x20000000 | 1) == 0),
            }
        }
    }
    fn matches(&self, target: &str) -> bool {
        unsafe {
            match self {
                Self::Standard(p) => p.CurrentValue(),
                Self::NativeEdit(_, p) => p.DocumentRange().and_then(|r| r.GetText(12000)),
            }
            .is_ok_and(|v| same(&v.to_string(), target))
        }
    }
    fn set(&self, value: &str) -> Option<()> {
        unsafe {
            match self {
                Self::Standard(p) => p.SetValue(&BSTR::from(value)),
                Self::NativeEdit(..) => return None,
            }
            .ok()
        }
    }
}

fn allowed(name: &str) -> bool {
    let low = name.to_lowercase();
    safe_label(name)
        && ![
            "address and search",
            "address bar",
            "search or enter address",
            "search or type web address",
            "omnibox",
            "urlbar",
            "passcode",
            "pin code",
            "captcha",
            "otp",
            "cvv",
            "cvc",
            "cardholder",
            "card expiry",
            "expiration date",
            "creditcard",
            "cardnumber",
            "cc-number",
            "cc-csc",
            "social security",
            "routing number",
            "bank account",
            "secret",
            "passphrase",
            "auth code",
            "recovery code",
            "one time",
            "access key",
            "apikey",
            "server console",
        ]
        .iter()
        .any(|v| low.contains(v))
        && low != "pin"
}

// Match ordinary labels first. Narrow spelling variants are role names, not
// app-specific selectors, page paths, or coordinates.
fn key(text: &str) -> String {
    let lower = text.trim().to_lowercase();
    let compact = lower
        .trim_end_matches("(required)")
        .chars()
        .filter(|c| c.is_alphanumeric())
        .collect::<String>();
    match compact.as_str() {
        "to" | "torecipients" | "recipient" | "recipients" | "recipientemail" | "recipientaddress" => "to".into(),
        "subjectline" | "emailsubject" => "subject".into(),
        "body" | "messagebody" | "emailbody" | "messagetext" => "message".into(),
        _ => compact,
    }
}

fn field(s: &Selection, e: IUIAutomationElement) -> Option<Field> {
    // SAFETY: surface only keyboard-focusable, writable, non-secret elements
    // with an independent accessibility label and a real on-window hit.
    unsafe {
        if !e.CurrentIsKeyboardFocusable().ok()?.as_bool() || !visible(s, &e) {
            return None;
        }
        inspect(&e, false, true)?;
        let class = e.CurrentClassName().ok()?.to_string().to_lowercase();
        let id = e.CurrentAutomationId().ok()?.to_string();
        if class.contains("omnibox")
            || class.contains("password")
            || id == "view_1012"
            || (!id.is_empty() && !allowed(&id))
        {
            return None;
        }
        let native_edit = class == "edit" || class.starts_with("windowsforms10.edit.") || class.starts_with("richedit");
        if e.CurrentControlType().ok()? == UIA_DocumentControlTypeId && !native_edit {
            return None;
        }
        let pattern = match e.GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId) {
            Ok(p) => Writable::Standard(p),
            Err(_) if native_edit => Writable::NativeEdit(
                e.GetCurrentPatternAs::<IUIAutomationLegacyIAccessiblePattern>(UIA_LegacyIAccessiblePatternId)
                    .ok()?,
                e.GetCurrentPatternAs::<IUIAutomationTextPattern>(UIA_TextPatternId)
                    .ok()?,
            ),
            Err(_) => return None,
        };
        if !pattern.writable() {
            return None;
        }
        let name = label(&e)?;
        if !allowed(&name) || key(&name).is_empty() {
            return None;
        }
        Some(Field {
            name,
            element: e,
            pattern,
        })
    }
}

fn query(s: &Selection, a: &IUIAutomation, root: &IUIAutomationElement, complete: bool) -> Option<Vec<Field>> {
    // One native query avoids walking every link or row in a long page.
    unsafe {
        let kind = |id: UIA_CONTROLTYPE_ID| {
            a.CreatePropertyCondition(UIA_ControlTypePropertyId, &VARIANT::from(id.0))
                .ok()
        };
        let edits = a
            .CreateOrCondition(&kind(UIA_EditControlTypeId)?, &kind(UIA_ComboBoxControlTypeId)?)
            .ok()?;
        let edits = a.CreateOrCondition(&edits, &kind(UIA_DocumentControlTypeId)?).ok()?;
        // A custom text editor can advertise writable value and text
        // patterns without using the standard Edit role. Do not treat
        // every custom widget (including sliders) as a text field.
        let has = |id| a.CreatePropertyCondition(id, &VARIANT::from(true)).ok();
        let text = a
            .CreateAndCondition(
                &has(UIA_IsTextPatternAvailablePropertyId)?,
                &has(UIA_IsValuePatternAvailablePropertyId)?,
            )
            .ok()?;
        let custom = a.CreateAndCondition(&kind(UIA_CustomControlTypeId)?, &text).ok()?;
        let edits = a.CreateOrCondition(&edits, &custom).ok()?;
        let edits = a
            .CreateAndCondition(
                &edits,
                &a.CreatePropertyCondition(UIA_IsOffscreenPropertyId, &VARIANT::from(false))
                    .ok()?,
            )
            .ok()?;
        let list = root.FindAll(TreeScope_Descendants, &edits).ok()?;
        let count = list.Length().ok()?;
        let mut out = vec![];
        for i in 0..count {
            if !s.current() {
                return None;
            }
            if let Some(f) = field(s, list.GetElement(i).ok()?) {
                out.push(f);
            }
            if !complete && out.len() >= 16 {
                break;
            }
        }
        Some(out)
    }
}

fn field_indices<'a>(names: impl Iterator<Item = &'a str>, filter: &str) -> Vec<usize> {
    let all = filter.is_empty() || filter == "fields";
    let want = key(filter);
    let mut matches = Vec::new();
    for (index, name) in names.enumerate() {
        let exact = !all && key(name) == want;
        if all || exact || name.to_lowercase().contains(filter) {
            matches.push((!exact, index));
        }
    }
    matches.sort_by_key(|(rank, _)| *rank);
    matches
        .into_iter()
        .take(16)
        .map(|(_, index)| index)
        .collect()
}

pub(super) fn outline(
    s: &Selection,
    a: &IUIAutomation,
    root: &IUIAutomationElement,
    filter: &str,
) -> Option<Vec<Value>> {
    // Only the unfiltered summary may stop at its display limit. A
    // specific field lookup and uniqueness checks cover all candidates.
    let fields = query(s, a, root, !filter.is_empty() && filter != "fields")?;
    let mut rows = Vec::new();
    for i in field_indices(fields.iter().map(|f| f.name.as_str()), filter) {
        if !s.current() {
            return None;
        }
        let f = &fields[i];
        let mut row = json!({"kind":"field","label":f.name});
        // Report a newly focused editor even when its label was already
        // visible. Discard the local value immediately after the empty check.
        if unsafe { f.element.CurrentHasKeyboardFocus() }.is_ok_and(|v| v.as_bool())
            && readable(s, f)
            && unsafe { f.element.CurrentIsPassword() }.is_ok_and(|v| !v.as_bool())
        {
            row["focused"] = json!(true);
            if let Writable::Standard(p) = &f.pattern {
                if unsafe { p.CurrentValue() }.is_ok_and(|v| v.is_empty()) {
                    row["empty"] = json!(true);
                }
            }
        }
        if let Some(id) = catalog::identity(s, &f.element, false) {
            row["_local"] = json!(id);
        }
        // Ancestor lookups cross process boundaries. Resolve the path only
        // when the field name alone cannot distinguish candidates.
        if fields.iter().enumerate().any(|(j, other)| j != i && key(&other.name) == key(&f.name)) {
            let path = ancestors(a, &f.element, root);
            if !path.is_empty() {
                row["in"] = json!(path);
            }
        }
        rows.push(row);
    }
    Some(rows)
}

fn valid(edits: &[Edit]) -> bool {
    (1..=8).contains(&edits.len())
        && edits.iter().all(|v| {
            allowed(&v.label)
                && !key(&v.label).is_empty()
                && !v.text.trim().is_empty()
                && !v.text.ends_with('\n')
                && v.text.len() <= 10000
                && !v.text.chars().any(|c| c.is_control() && c != '\n')
                && !v.text.to_lowercase().contains("javascript:")
        })
}

fn same(value: &str, want: &str) -> bool {
    value.replace("\r\n", "\n").replace('\r', "\n").trim_end_matches('\n') == want.trim_end_matches('\n')
}

fn readable(s: &Selection, f: &Field) -> bool {
    s.current() && visible(s, &f.element) && label(&f.element).as_ref() == Some(&f.name) && f.pattern.writable()
}
fn same_field(s: &Selection, f: &Field, edit: &Edit) -> bool {
    edit.identity.is_none_or(|id| {
        id != 0 && edit.label == f.name && catalog::identity(s, &f.element, false) == Some(id)
    })
}
fn verified(s: &Selection, f: &Field, edit: &Edit) -> bool {
    readable(s, f) && same_field(s, f, edit) && f.pattern.matches(&edit.text)
}

fn web_edit_parts(value: &str) -> Option<(&str, &str)> {
    // Contenteditable can discard a trailing space during SetValue.
    // Keep separators with the last character for the real input event.
    let (i, _) = value.char_indices().next_back()?;
    let split = value[..i].trim_end_matches(' ').len();
    Some(value.split_at(split))
}

// A composite editor can give keyboard focus to its inner Edit while the
// writable ValuePattern and stable reference belong to its ComboBox. Prove
// direct containment and the same label. Never redirect input to a sibling.
fn field_focused(s: &Selection, a: &IUIAutomation, f: &Field, allow_child: bool) -> Option<bool> {
    unsafe {
        let active = a.GetFocusedElement().ok()?;
        if a.CompareElements(&active, &f.element).ok()?.as_bool() {
            return Some(true);
        }
        if !allow_child
            || f.element.CurrentControlType().ok()? != UIA_ComboBoxControlTypeId
            || active.CurrentControlType().ok()? != UIA_EditControlTypeId
            || active.CurrentProcessId().ok()? != f.element.CurrentProcessId().ok()?
            || active.CurrentIsPassword().ok()?.as_bool()
            || !active.CurrentHasKeyboardFocus().ok()?.as_bool()
            || !visible(s, &active)
            || label(&active)? != f.name
        {
            return Some(false);
        }
        let parent = a.ControlViewWalker().ok()?.GetParentElement(&active).ok()?;
        let value = active.GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId).ok()?;
        Some(a.CompareElements(&parent, &f.element).ok()?.as_bool()
            && !value.CurrentIsReadOnly().ok()?.as_bool()
            && matches!(&f.pattern, Writable::Standard(p) if p.CurrentValue().ok()? == value.CurrentValue().ok()?)
            && s.current())
    }
}

fn write(s: &Selection, a: &IUIAutomation, f: &Field, edit: &Edit, empty_only: bool) -> Option<()> {
    if !readable(s, f) || !same_field(s, f, edit) {
        return None;
    }
    if verified(s, f, edit) {
        return Some(());
    }
    // Never send Tab, Enter or submit commands. SetValue updates the
    // specific element, without the clipboard or a global typing target.
    unsafe {
        f.element.SetFocus().ok()?;
        let mut focused = false;
        for _ in probes(96) {
            if !s.current() {
                return None;
            }
            if field_focused(s, a, f, !empty_only)? {
                focused = true;
                break;
            }
        }
        if !focused || !readable(s, f) || !same_field(s, f, edit) || !s.current() || empty_only && !f.pattern.matches("") {
            return None;
        }
        let value = if f.element.CurrentFrameworkId().ok()?.to_string() == "Chrome" {
            edit.text.clone()
        } else {
            edit.text.replace('\n', "\r\n")
        };
        let web_edit = f.element.CurrentFrameworkId().ok()?.to_string() == "Chrome"
            && f.element.CurrentControlType().ok()? == UIA_EditControlTypeId;
        if empty_only {
            // No selection, key events, opener or overwrite in a partial
            // request. Use only an exact writable ValuePattern control.
            if !f.pattern.matches("") || !s.current() {
                return None;
            }
            f.pattern.set(&value)?;
        } else if matches!(f.pattern, Writable::NativeEdit(..)) {
            // Multiline EDIT has no ValuePattern. Legacy setters can change
            // the accessibility override without a real input notification.
            // Only edit a standard child of the verified foreground window.
            use windows::Win32::{
                Foundation::{LPARAM, WPARAM},
                UI::WindowsAndMessaging::*,
            };
            let child = f.element.CurrentNativeWindowHandle().ok()?;
            let mut buf = [0u16; 160];
            let n = GetClassNameW(child, &mut buf);
            let class = String::from_utf16_lossy(&buf[..n as usize]).to_lowercase();
            let style = GetWindowLongW(child, GWL_STYLE);
            if !(class=="edit" || class.starts_with("windowsforms10.edit.") || class.starts_with("richedit"))
                || style==0 || style & (0x20|0x800)!=0 // ES_PASSWORD / ES_READONLY
                || probe::pid_of(child)!=s.pid || child==probe::hwnd(s.hwnd)
                || GetAncestor(child,GA_ROOT)!=probe::hwnd(s.hwnd) || !s.current()
            {
                return None;
            }
            const EM_SETSEL: u32 = 0xb1;
            const EM_REPLACESEL: u32 = 0xc2;
            let wide = windows::core::HSTRING::from(value.as_str());
            if SendMessageTimeoutW(child, EM_SETSEL, WPARAM(0), LPARAM(-1), SMTO_ABORTIFHUNG, 350, None).0 == 0
                || !readable(s, f)
                || !same_field(s, f, edit)
                || !a
                    .CompareElements(&a.GetFocusedElement().ok()?, &f.element)
                    .ok()?
                    .as_bool()
                || probe::pid_of(child) != s.pid
                || !s.current()
                || SendMessageTimeoutW(
                    child,
                    EM_REPLACESEL,
                    WPARAM(1),
                    LPARAM(wide.as_ptr() as isize),
                    SMTO_ABORTIFHUNG,
                    350,
                    None,
                )
                .0 == 0
            {
                return None;
            }
        } else if web_edit {
            // Some providers change the displayed text without raising input
            // or EN_CHANGE. Finish with a real edit on the same focused
            // element. Never generate Enter or copy the text to the clipboard.
            let (prefix, last) = web_edit_parts(&value)?;
            if !prefix.is_empty() {
                f.pattern.set(prefix)?;
                for _ in probes(160) {
                    if !s.current() {
                        return None;
                    }
                    if f.pattern.matches(prefix) {
                        break;
                    }
                }
                if !f.pattern.matches(prefix) {
                    return None;
                }
            }
            let check = || -> Option<()> {
                (readable(s, f)
                    && same_field(s, f, edit)
                    && a.CompareElements(&a.GetFocusedElement().ok()?, &f.element)
                        .ok()?
                        .as_bool())
                .then_some(())
            };
            check()?;
            s.post(&super::super::chord(if prefix.is_empty() {
                "ctrl+a"
            } else {
                "ctrl+end"
            })?)?;
            check()?;
            s.post(&[super::super::Event::Unicode { text: last.to_string() }])?;
        } else {
            f.pattern.set(&value)?;
        }
    }
    for _ in probes(200) {
        if !s.current() {
            return None;
        }
        if verified(s, f, edit) {
            return Some(());
        }
    }
    None
}

// 1 verified, 0 no matching fields, -1 unavailable, -4 editor collision.
// -2 means possibly partial. Never automatically repeat a write or opener.
fn apply(s: &Selection, edits: &[Edit], open: Option<&str>, prepared: Option<&[String]>) -> Option<i32> {
    let empty_only = prepared.is_some();
    if !valid(edits) || !s.current() || (empty_only || open.is_some()) && edits.iter().any(|e| e.identity.is_some()) {
        return None;
    }
    let names = edits.iter().map(|edit| key(&edit.label)).collect::<Vec<_>>();
    if names.iter().enumerate().any(|(i, name)| names[..i].contains(name)) {
        return Some(0);
    }
    let a = automation()?;
    focus(&a, false)?;
    let root = unsafe { a.ElementFromHandle(probe::hwnd(s.hwnd)) }.ok()?;
    let mut fields = query(s, &a, &root, true)?;
    if let Some(text) = open {
        if !safe_label(text) {
            return None;
        }
        // A new-form request is never permission to overwrite an open draft.
        if fields.iter().any(|f| names.contains(&key(&f.name))) {
            return Some(-4);
        }
        if !perform(s, &a, &Step::Invoke { text: text.to_owned() }, text, None, true)? {
            return Some(super::super::NO_CONTROL);
        }
        // Many web apps mount an editor asynchronously. Only poll for the
        // complete set of fields. Do not invoke twice or send a navigation key.
        for _ in probes(1800) {
            if !s.current() {
                return None;
            }
            focus(&a, false)?;
            fields = query(s, &a, &root, true)?;
            if names.iter().all(|name| fields.iter().any(|f| key(&f.name) == *name)) {
                break;
            }
        }
    } else if fields.is_empty() {
        // Chromium may still be publishing its initial accessibility tree.
        for _ in probes(125) {
            if !s.current() {
                return None;
            }
            fields = query(s, &a, &root, true)?;
            if !fields.is_empty() {
                break;
            }
        }
    }
    let mut indices = Vec::new();
    for edit in edits {
        let want = key(&edit.label);
        let mut matches = fields.iter().enumerate().filter(|(_, f)| key(&f.name) == want && same_field(s, f, edit));
        let Some((index, _)) = matches.next() else {
            return Some(0);
        };
        if matches.next().is_some() || indices.contains(&index) {
            return Some(0);
        }
        indices.push(index);
    }
    if empty_only {
        for (&index, edit) in indices.iter().zip(edits) {
            let f = &fields[index];
            if !readable(s, f)
                || !matches!(f.pattern, Writable::Standard(..))
                || unsafe { f.element.CurrentControlType().ok()? } != UIA_EditControlTypeId
                || (!f.pattern.matches("") && !verified(s, f, edit))
            {
                return Some(-4);
            }
        }
    }
    // Autocomplete controls often turn text into a selection on blur.
    // Keep a lone combobox focused for the final readback.
    let mut order = indices.iter().zip(edits).collect::<Vec<_>>();
    order.sort_by_key(|(index, _)| unsafe {
        fields[**index].element.CurrentControlType().ok() == Some(UIA_ComboBoxControlTypeId)
    });
    for (&index, edit) in order {
        // A previous successful write is read-only, even if someone has
        // cleared the control in the meantime. Never refill a cleared field.
        if prepared.is_some_and(|names| names.iter().any(|label| key(label) == key(&edit.label))) {
            if !verified(s, &fields[index], edit) {
                return Some(-4);
            }
            continue;
        }
        if focus(&a, false).is_none() || write(s, &a, &fields[index], edit, empty_only).is_none() {
            return Some(-2);
        }
    }
    for (&index, edit) in indices.iter().zip(edits) {
        if !verified(s, &fields[index], edit) {
            return Some(-2);
        }
    }
    (s.current() && focus(&a, false).is_some()).then_some(1)
}

// The address editor may disappear as soon as another field receives
// focus. Resolve just the specific control selected by the verified dialog,
// even when more than one form has a field with the same name.
fn apply_focused(s: &Selection, edit: &Edit, rect: [i32; 4]) -> Option<i32> {
    if !valid(std::slice::from_ref(edit)) || !s.current() {
        return None;
    }
    let a = automation()?;
    let root = unsafe { a.ElementFromHandle(probe::hwnd(s.hwnd)) }.ok()?;
    let fields = query(s, &a, &root, true)?;
    let active = unsafe { a.GetFocusedElement() }.ok()?;
    let f = fields.iter().find(|f| unsafe {
        key(&f.name) == key(&edit.label) && a.CompareElements(&active, &f.element).is_ok_and(|v| v.as_bool())
    })?;
    let bounds = unsafe { f.element.CurrentBoundingRectangle() }.ok()?;
    if [bounds.left, bounds.top, bounds.right, bounds.bottom] != rect || !s.current() {
        return None;
    }
    if write(s, &a, f, edit, false).is_none() {
        return Some(-2);
    }
    Some(if verified(s, f, edit) { 1 } else { -2 })
}

/// # Safety
/// The worker exclusively owns a live selection and a readable UTF-8 buffer.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ff_fill(s: *mut Selection, buf: *const u8, n: usize) -> i32 {
    if !init() || s.is_null() || buf.is_null() || !(1..=16384).contains(&n) {
        return -1;
    }
    let target = unsafe { &mut *s };
    let Ok(request) = serde_json::from_slice::<Request>(unsafe { std::slice::from_raw_parts(buf, n) }) else {
        return -1;
    };
    let Some(rect) = target.bounds() else {
        return -1;
    };
    if target.rect == [0; 4] {
        target.rect = rect;
    }
    match request {
        Request::Current(edits) => apply(target, &edits, None, None),
        Request::Empty { empty_only, verified } => apply(target, &empty_only, None, Some(&verified)),
        Request::New { open, fields } => apply(target, &fields, Some(&open), None),
        Request::Focused { focused, rect } if focused.identity.is_none() => apply_focused(target, &focused, rect),
        Request::Focused { .. } => None,
    }
    .unwrap_or(-1)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn early_form_requires_only_fields_without_actions() {
        let value = r#"{"empty_only":[{"label":"Summary","text":"An update"}]}"#;
        let Request::Empty { empty_only, verified } = serde_json::from_str(value).unwrap() else {
            panic!()
        };
        assert!(valid(&empty_only));
        assert!(verified.is_empty());
        let checked = value.replacen('{', r#"{"verified":["Summary"],"#, 1);
        assert!(matches!(serde_json::from_str::<Request>(&checked),
            Ok(Request::Empty { verified, .. }) if verified == ["Summary"]));
        for key in ["open", "submit", "focused", "fields", "replace"] {
            let mixed = value.replacen('{', &format!(r#"{{"{key}":"Go","#), 1);
            assert!(serde_json::from_str::<Request>(&mixed).is_err());
        }
    }
    #[test]
    fn focused_edit_requires_one_label_and_exact_bounds() {
        let request = r#"{"focused":{"label":"To","text":"draft@example.org"},"rect":[1,2,30,40]}"#;
        assert!(matches!(serde_json::from_str(request), Ok(Request::Focused { .. })));
        assert!(serde_json::from_str::<Request>(&request.replace(",40", "")).is_err());
        assert!(
            serde_json::from_str::<Request>(&request.replace("{\"focused\"", "{\"open\":\"Send\",\"focused\""))
                .is_err()
        );
    }
    #[test]
    fn web_final_character_keeps_word_separator() {
        assert_eq!(web_edit_parts("Coffee at 9"), Some(("Coffee at", " 9")));
        assert_eq!(web_edit_parts("Part  β"), Some(("Part", "  β")));
        assert_eq!(web_edit_parts("句"), Some(("", "句")));
        assert_eq!(web_edit_parts("coffee"), Some(("coffe", "e")));
    }
    #[test]
    fn targeted_fields_rank_exact_matches_before_limiting_output() {
        let names = (0..200).map(|i| format!("Title {i}")).chain(["Title".to_owned()]);
        let names = names.collect::<Vec<_>>();
        let result = field_indices(names.iter().map(String::as_str), "title");
        assert_eq!(result.len(), 16);
        assert_eq!(names[result[0]], "Title");
        assert_eq!(names[result[1]], "Title 0");
    }
    #[test]
    fn field_references_are_local_ids_only() {
        let request = r#"[{"label":"Caption","text":"Forest","identity":417}]"#;
        let Request::Current(fields) = serde_json::from_str(request).unwrap() else { panic!() };
        assert_eq!(fields[0].identity, Some(417));
        assert!(serde_json::from_str::<Request>(&request.replace("417", "-1")).is_err());
        assert!(serde_json::from_str::<Request>(&request.replace("identity", "ref")).is_err());
        let names = ["Caption", "Heading", "Caption"];
        assert_eq!(field_indices(names.into_iter(), "caption"), vec![0, 2]);
    }
    #[test]
    fn match_names_without_guessing_arbitrary_substrings() {
        assert_eq!(key("To recipients"), key("To"));
        assert_eq!(key("Message body"), key("Body"));
        assert_eq!(key("First Name (required)"), key("First name"));
        assert_ne!(key("Copy to"), key("To"));
        assert_ne!(key("Username"), key("Name"));
        assert_ne!(key("Bcc"), key("Cc"));
    }
    #[test]
    fn secrets_browser_chrome_and_commands_are_not_fields() {
        for n in [
            "Password",
            "Card number",
            "Address and search bar",
            "CVV",
            "OTP",
            "API key",
            "Send",
            "Verify payment",
        ] {
            assert!(!allowed(n));
        }
        assert!(allowed("To recipients") && allowed("Project notes"));
    }
}
