//! UI Automation controls on the same visible, verified window as the last frame.
//! Only labels and control state leave this module. Field contents stay local.
use super::{Selection, Step, automation, focus, init, inspect, probe};
use serde_json::{Value, json};
use std::{thread::sleep, time::Duration};
use windows::Win32::{
    Foundation::POINT,
    System::Variant::VARIANT,
    UI::{
        Accessibility::*,
        WindowsAndMessaging::{GA_ROOT, GetAncestor, WindowFromPoint},
    },
};
#[path = "catalog.rs"]
mod catalog;
#[path = "fields.rs"]
mod fields;
pub(super) use fields::select_unique;

// Run the first read immediately. Back off only while the requested
// condition is false. A slow provider consumes the same time budget.
struct Probes {
    deadline: std::time::Instant,
    interval: u64,
}
fn probes(ms: u64) -> Probes {
    Probes {
        deadline: std::time::Instant::now() + Duration::from_millis(ms),
        interval: 0,
    }
}
impl Iterator for Probes {
    type Item = ();
    fn next(&mut self) -> Option<()> {
        if self.interval > 0 {
            let left = self.deadline.checked_duration_since(std::time::Instant::now())?;
            if left.is_zero() {
                return None;
            }
            sleep(left.min(Duration::from_millis(self.interval)));
        }
        self.interval = (self.interval * 2).clamp(6, 48);
        Some(())
    }
}

pub(super) fn safe_label(name: &str) -> bool {
    let lower = name.to_lowercase();
    !name.trim().is_empty()
        && name.len() <= 160
        && !name.chars().any(char::is_control)
        && super::permitted_surface(&lower)
        && ![
            "passkey",
            "sign-in",
            "authentication",
            "security",
            "administrator",
            "firewall",
            "defender",
            "protection",
            "recovery",
            "accounts",
            "credentials",
            "reset",
            "remove",
            "uninstall",
            "format drive",
            "erase",
            "factory",
            "allow access",
            "permissions",
            "restart",
            "shut down",
            "turn off computer",
            "disable device",
            "disconnect",
            "pair device",
            "share",
            "upload",
            "remote desktop",
            "developer mode",
            "registry",
            "encryption",
            "bitlocker",
            "run as",
            "execute",
            "sk-",
            "token",
            "http:",
            "https:",
            "@",
            "verification",
            "private key",
            "billing",
            "checkout",
            "command prompt",
            "powershell",
            "banking",
            "wallet",
        ]
        .iter()
        .any(|v| lower.contains(v))
}

fn label(e: &IUIAutomationElement) -> Option<String> {
    // SAFETY: UIA getters on an element in our foreground subtree.
    unsafe {
        inspect(e, false, true)?;
        if e.CurrentIsOffscreen().ok()?.as_bool() || !e.CurrentIsEnabled().ok()?.as_bool() {
            return None;
        }
        let mut text = e.CurrentName().ok()?.to_string();
        if text.trim().is_empty() {
            let named = e.CurrentLabeledBy().ok()?;
            if named.CurrentIsPassword().ok()?.as_bool() {
                return None;
            }
            text = named.CurrentName().ok()?.to_string();
        }
        let name = text.trim();
        safe_label(name).then(|| name.to_owned())
    }
}

fn visible(s: &Selection, e: &IUIAutomationElement) -> bool {
    unsafe { e.CurrentBoundingRectangle().is_ok_and(|r| visible_rect(s, r)) }
}
fn visible_rect(s: &Selection, r: windows::Win32::Foundation::RECT) -> bool {
    // Verify a real hit inside the window, even for controls operated by name.
    unsafe {
        if r.right <= r.left || r.bottom <= r.top {
            return false;
        }
        let point = POINT {
            x: ((i64::from(r.left) + i64::from(r.right)) / 2) as i32,
            y: ((i64::from(r.top) + i64::from(r.bottom)) / 2) as i32,
        };
        let [left, top, w, h] = s.rect;
        (left..left + w).contains(&point.x)
            && (top..top + h).contains(&point.y)
            && GetAncestor(WindowFromPoint(point), GA_ROOT) == probe::hwnd(s.hwnd)
    }
}

fn items(s: &Selection, a: &IUIAutomation, all: bool) -> Option<IUIAutomationElementArray> {
    let mut kinds = vec![
        UIA_SliderControlTypeId,
        UIA_SpinnerControlTypeId,
        UIA_CheckBoxControlTypeId,
        UIA_RadioButtonControlTypeId,
        UIA_ComboBoxControlTypeId,
        UIA_ButtonControlTypeId,
        UIA_GroupControlTypeId,
        UIA_TabItemControlTypeId,
        UIA_MenuItemControlTypeId,
    ];
    if all {
        kinds.extend([
            UIA_ListItemControlTypeId,
            UIA_TreeItemControlTypeId,
            UIA_HyperlinkControlTypeId,
            UIA_CustomControlTypeId,
            UIA_SplitButtonControlTypeId,
        ]);
    }
    // SAFETY: scoped to descendants of the already verified top-level handle.
    unsafe {
        let root = a.ElementFromHandle(probe::hwnd(s.hwnd)).ok()?;
        let conditions = kinds
            .into_iter()
            .map(|k| {
                a.CreatePropertyCondition(UIA_ControlTypePropertyId, &VARIANT::from(k.0))
                    .ok()
            })
            .collect::<Vec<_>>();
        if conditions.iter().any(Option::is_none) {
            return None;
        }
        let mut condition = a.CreateOrConditionFromNativeArray(&conditions).ok()?;
        for (id, value) in [
            (UIA_IsOffscreenPropertyId, false),
            (UIA_IsPasswordPropertyId, false),
            (UIA_IsEnabledPropertyId, true),
        ] {
            let filter = a.CreatePropertyCondition(id, &VARIANT::from(value)).ok()?;
            condition = a.CreateAndCondition(&condition, &filter).ok()?;
        }
        // A miss by exact name can leave hundreds of candidates. Cache
        // their names together so only empty (LabeledBy) and matching
        // captions need live property reads. Keep live handles for checks.
        if all
            && let Ok(request) = a.CreateCacheRequest()
            && request.AddProperty(UIA_NamePropertyId).is_ok()
            && let Ok(list) = root.FindAllBuildCache(TreeScope_Descendants, &condition, &request)
        {
            return Some(list);
        }
        root.FindAll(TreeScope_Descendants, &condition).ok()
    }
}

fn range(e: &IUIAutomationElement) -> Option<IUIAutomationRangeValuePattern> {
    unsafe {
        let p = e
            .GetCurrentPatternAs::<IUIAutomationRangeValuePattern>(UIA_RangeValuePatternId)
            .ok()?;
        (!p.CurrentIsReadOnly().ok()?.as_bool()).then_some(p)
    }
}

fn describe(e: &IUIAutomationElement, name: String) -> Option<Value> {
    unsafe {
        if let Some(p) = range(e) {
            return Some(json!({"label":name,"kind":"range","min":p.CurrentMinimum().ok()?,
                "max":p.CurrentMaximum().ok()?,"current":p.CurrentValue().ok()?}));
        }
        if let Ok(p) = e.GetCurrentPatternAs::<IUIAutomationTogglePattern>(UIA_TogglePatternId) {
            let v = p.CurrentToggleState().ok()?;
            return Some(json!({"label":name,"kind":"toggle","state":if v==ToggleState_On{"on"}
                else if v==ToggleState_Off{"off"}else{"mixed"}}));
        }
        if let Ok(p) = e.GetCurrentPatternAs::<IUIAutomationSelectionItemPattern>(UIA_SelectionItemPatternId) {
            return Some(json!({"label":name,"kind":"option","selected":p.CurrentIsSelected().ok()?.as_bool()}));
        }
        if let Ok(p) = e.GetCurrentPatternAs::<IUIAutomationExpandCollapsePattern>(UIA_ExpandCollapsePatternId) {
            return Some(
                json!({"label":name,"kind":"group","expanded":p.CurrentExpandCollapseState().ok()?==ExpandCollapseState_Expanded}),
            );
        }
        if invokable(e.CurrentControlType().ok()?) && activation(e).is_some() {
            return Some(json!({"label":name,"kind":"button"}));
        }
    }
    None
}

// Only expose named containers. Do not walk past a document or the app
// boundary, read editor contents or return Windows accessibility identifiers.
fn ancestors(a: &IUIAutomation, e: &IUIAutomationElement, root: &IUIAutomationElement) -> Vec<String> {
    let mut names = Vec::new();
    unsafe {
        let Ok(walker) = a.ControlViewWalker() else {
            return names;
        };
        let mut node = e.clone();
        for _ in 0..7 {
            let Ok(parent) = walker.GetParentElement(&node) else {
                break;
            };
            if !a.CompareElements(&parent, root).is_ok_and(|same| !same.as_bool()) {
                break;
            }
            let Ok(kind) = parent.CurrentControlType() else { break };
            if [
                UIA_WindowControlTypeId,
                UIA_DocumentControlTypeId,
                UIA_EditControlTypeId,
            ]
            .contains(&kind)
            {
                break;
            }
            if [
                UIA_GroupControlTypeId,
                UIA_ToolBarControlTypeId,
                UIA_MenuControlTypeId,
                UIA_TabItemControlTypeId,
                UIA_ListControlTypeId,
                UIA_TreeControlTypeId,
                UIA_PaneControlTypeId,
            ]
            .contains(&kind)
            {
                if let Some(name) = label(&parent).filter(|v| v.len() <= 64 && !names.contains(v)) {
                    names.push(name);
                    if names.len() == 3 {
                        break;
                    }
                }
            }
            node = parent;
        }
    }
    names.reverse();
    names
}

fn inventory(s: &Selection, filter: &str) -> Option<Vec<Value>> {
    if !s.current() {
        return None;
    }
    let a = automation()?;
    focus(&a, false)?;
    let root = unsafe { a.ElementFromHandle(probe::hwnd(s.hwnd)) }.ok()?;
    let mut output = fields::outline(s, &a, &root, filter)?;
    if filter == "fields" || output.len() >= 24 {
        return s.current().then_some(output);
    }
    let before = output.len();
    if catalog::discover(s, &a, &root, filter, &mut output).is_some() && output.len() > before {
        return s.current().then_some(output);
    }
    // Older providers may not support cached subtree requests or may
    // supply only LabeledBy. Keep the direct reader for those surfaces.
    if !s.current() {
        return None;
    }
    let list = items(s, &a, !filter.is_empty())?;
    let mut buttons = Vec::new();
    let started = std::time::Instant::now();
    for i in 0..unsafe { list.Length() }
        .ok()?
        .min(if filter.is_empty() { 100 } else { 256 })
    {
        if output.len() >= 24 || started.elapsed() > Duration::from_millis(350) {
            break;
        }
        if !s.current() {
            return None;
        }
        let Ok(e) = (unsafe { list.GetElement(i) }) else {
            continue;
        };
        if !visible(s, &e) {
            continue;
        }
        if let Some(mut row) = label(&e).and_then(|name| describe(&e, name)) {
            // A matching field label must not hide a different pattern.
            // Resolution still checks role and uniqueness before dispatch.
            let path = ancestors(&a, &e, &root);
            if !filter.is_empty()
                && !row["label"].as_str()?.to_lowercase().contains(filter)
                && !path.iter().any(|name| name.to_lowercase().contains(filter))
            {
                continue;
            }
            if !path.is_empty() {
                row["in"] = json!(path);
            }
            // Keep the first toolbar from crowding out the page's values.
            if row["kind"] == "button" {
                if buttons.len() < 24 {
                    buttons.push(row);
                }
            } else {
                output.push(row);
            }
        }
    }
    output.extend(buttons.into_iter().take(24 - output.len()));
    focus(&a, false)?;
    s.current().then_some(output)
}

const INVOKABLE: [UIA_CONTROLTYPE_ID; 5] = [
    UIA_ButtonControlTypeId,
    UIA_HyperlinkControlTypeId,
    UIA_MenuItemControlTypeId,
    UIA_SplitButtonControlTypeId,
    UIA_CustomControlTypeId,
];
fn invokable(kind: UIA_CONTROLTYPE_ID) -> bool {
    INVOKABLE.contains(&kind)
}

fn supported_default(value: &str) -> bool {
    matches!(
        value.trim().to_lowercase().as_str(),
        "press" | "click" | "open" | "expand" | "select" | "choose" | "check" | "activate"
    )
}
// Probe once, dispatch once. Never try another activation method after
// an error from a provider that might already have acted.
enum Activation {
    Invoke(IUIAutomationInvokePattern),
    Default(IUIAutomationLegacyIAccessiblePattern),
}
fn activation(e: &IUIAutomationElement) -> Option<Activation> {
    unsafe {
        if let Ok(p) = e.GetCurrentPatternAs::<IUIAutomationInvokePattern>(UIA_InvokePatternId) {
            return Some(Activation::Invoke(p));
        }
        let p = e
            .GetCurrentPatternAs::<IUIAutomationLegacyIAccessiblePattern>(UIA_LegacyIAccessiblePatternId)
            .ok()?;
        supported_default(&p.CurrentDefaultAction().ok()?.to_string()).then_some(Activation::Default(p))
    }
}
impl Activation {
    fn run(self, s: &Selection) -> Option<()> {
        unsafe {
            match self {
                Self::Invoke(p) if s.current() => p.Invoke().ok(),
                Self::Default(p) if supported_default(&p.CurrentDefaultAction().ok()?.to_string()) && s.current() => {
                    p.DoDefaultAction().ok()
                }
                _ => None,
            }
        }
    }
}

// The outer Option represents a valid lookup. Only an empty inner result
// may prompt visual discovery. Ambiguity, access or focus failures stop.
fn resolve(
    s: &Selection,
    a: &IUIAutomation,
    text: &str,
    step: &Step,
    expected: Option<u64>,
) -> Option<Option<IUIAutomationElement>> {
    if !safe_label(text) {
        return None;
    }
    // Query the provider by name before enumerating a page of links, tabs or
    // messages. Never truncate a match set and treat the first hit as unique.
    let (list, fallback) = {
        // SAFETY: only the verified foreground subtree is queried.
        unsafe {
            let root = a.ElementFromHandle(probe::hwnd(s.hwnd)).ok()?;
            let condition = a
                .CreatePropertyConditionEx(
                    UIA_NamePropertyId,
                    &VARIANT::from(text.trim()),
                    PropertyConditionFlags_IgnoreCase,
                )
                .ok()?;
            let matches = root.FindAll(TreeScope_Descendants, &condition).ok()?;
            if matches.Length().ok()? == 0 {
                // Older controls sometimes expose a separate LabeledBy caption.
                (items(s, a, true)?, true)
            } else {
                (matches, false)
            }
        }
    };
    let name = text.trim().to_lowercase();
    let mut found = None;
    let count = unsafe { list.Length() }.ok()?;
    for i in 0..count {
        if !s.current() {
            return None;
        }
        let Ok(e) = (unsafe { list.GetElement(i) }) else {
            continue;
        };
        if fallback && let Ok(raw) = unsafe { e.CachedName() } {
            let caption = raw.to_string();
            if !caption.trim().is_empty() && caption.trim().to_lowercase() != name {
                continue;
            }
        }
        let Some(actual) = label(&e) else { continue };
        if actual.to_lowercase() != name || !visible(s, &e) {
            continue;
        }
        // A captioned group and its child button can share a label. Match
        // the requested UIA pattern as well as the name before testing uniqueness.
        let supported = unsafe {
            match step {
                Step::SetValue { .. } | Step::SetRange { .. } => range(&e).is_some(),
                Step::SetToggle { .. } => e
                    .GetCurrentPatternAs::<IUIAutomationTogglePattern>(UIA_TogglePatternId)
                    .is_ok(),
                Step::Choose { .. } => e
                    .GetCurrentPatternAs::<IUIAutomationSelectionItemPattern>(UIA_SelectionItemPatternId)
                    .is_ok(),
                Step::Expand { .. } | Step::Collapse { .. } => e
                    .GetCurrentPatternAs::<IUIAutomationExpandCollapsePattern>(UIA_ExpandCollapsePatternId)
                    .is_ok(),
                Step::Invoke { .. } => invokable(e.CurrentControlType().ok()?) && activation(&e).is_some(),
                _ => false,
            }
        };
        if !supported || expected.is_some_and(|id| catalog::identity(s, &e, false) != Some(id)) {
            continue;
        }
        if found.is_some() {
            return None;
        }
        found = Some(e);
    }
    if expected.is_some() && found.is_none() {
        return None;
    }
    (s.current() && focus(a, false).is_some()).then_some(found)
}

// Web apps can open only a title bar in a short viewport. Never use a
// browser or desktop maximize button. Restrict recovery to a new dialog
// under the same document, named after the exact action just requested.
fn document(a: &IUIAutomation, e: &IUIAutomationElement) -> Option<IUIAutomationElement> {
    unsafe {
        let walker = a.ControlViewWalker().ok()?;
        let mut node = e.clone();
        for _ in 0..32 {
            node = walker.GetParentElement(&node).ok()?;
            let kind = node.CurrentControlType().ok()?;
            if kind == UIA_DocumentControlTypeId {
                return Some(node);
            }
            if kind == UIA_WindowControlTypeId {
                return None;
            }
        }
    }
    None
}

fn descendants(
    a: &IUIAutomation,
    root: &IUIAutomationElement,
    kind: UIA_CONTROLTYPE_ID,
) -> Option<IUIAutomationElementArray> {
    unsafe {
        let condition = a
            .CreatePropertyCondition(UIA_ControlTypePropertyId, &VARIANT::from(kind.0))
            .ok()?;
        root.FindAll(TreeScope_Descendants, &condition).ok()
    }
}

/// Some rendered editors draw selections on a sibling layer. Accept only
/// passive group space over the sole page, never a different input or popup.
pub(super) fn page_layer(
    s: &Selection,
    a: &IUIAutomation,
    page: &IUIAutomationElement,
    hit: &IUIAutomationElement,
    point: POINT,
) -> Option<()> {
    let contains = |r: windows::Win32::Foundation::RECT| {
        (r.left..r.right).contains(&point.x) && (r.top..r.bottom).contains(&point.y)
    };
    // SAFETY: these are read-only queries on the verified foreground UIA tree.
    unsafe {
        if hit.CurrentControlType().ok()? != UIA_GroupControlTypeId
            || hit.CurrentProcessId().ok()? as u32 != s.pid
            || hit.CurrentIsKeyboardFocusable().ok()?.as_bool()
            || hit.CurrentIsOffscreen().ok()?.as_bool()
            || !contains(page.CurrentBoundingRectangle().ok()?)
            || !contains(hit.CurrentBoundingRectangle().ok()?)
            || hit.GetCurrentPatternAs::<IUIAutomationInvokePattern>(UIA_InvokePatternId).is_ok()
            || hit.GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId).is_ok()
        {
            return None;
        }
        inspect(hit, false, true)?;
        let walker = a.ControlViewWalker().ok()?;
        let parent = walker.GetParentElement(page).ok()?;
        let other = walker.GetParentElement(hit).ok()?;
        if !a.CompareElements(&parent, &other).ok()?.as_bool()
            || parent.CurrentControlType().ok()? != UIA_GroupControlTypeId
            || parent.CurrentProcessId().ok()? as u32 != s.pid
        {
            return None;
        }
        let all = a.CreateTrueCondition().ok()?;
        let layers = parent.FindAll(TreeScope_Children, &all).ok()?;
        let n = layers.Length().ok()?;
        if !(2..=32).contains(&n) {
            return None;
        }
        for i in 0..n {
            let peer = layers.GetElement(i).ok()?;
            if a.CompareElements(page, &peer).ok()?.as_bool() || peer.CurrentIsOffscreen().ok()?.as_bool() {
                continue;
            }
            if !contains(peer.CurrentBoundingRectangle().ok()?) {
                continue;
            }
            if peer.CurrentControlType().ok()? != UIA_GroupControlTypeId
                || peer.CurrentProcessId().ok()? as u32 != s.pid || peer.CurrentIsKeyboardFocusable().ok()?.as_bool()
            {
                return None;
            }
            inspect(&peer, false, true)?;
            let children = peer.FindAll(TreeScope_Descendants, &all).ok()?;
            let m = children.Length().ok()?;
            if m > 32 {
                return None;
            }
            for j in 0..m {
                let child = children.GetElement(j).ok()?;
                if !child.CurrentIsOffscreen().ok()?.as_bool() && contains(child.CurrentBoundingRectangle().ok()?) {
                    return None;
                }
            }
        }
        Some(())
    }
}

fn word_total(label: &str, selected: bool) -> Option<usize> {
    let parts = label.split_whitespace().collect::<Vec<_>>();
    let total = match parts.as_slice() {
        ["1", "of" | "/", n, "words" | "word"] if selected => *n,
        [n, "words" | "word"] if !selected => *n,
        _ => return None,
    };
    total.parse::<usize>().ok().filter(|n| (1..=999_999).contains(n))
}

pub(super) fn unchanged_total(meter: &IUIAutomationElement, before: usize) -> bool {
    label(meter).and_then(|n| word_total(&n.to_lowercase(), false)) == Some(before)
}

/// An image alone never identifies a text editor. Require independent, current
/// selection and typography controls in the same visible foreground subtree.
pub(super) fn selected_word(
    s: &Selection,
    a: &IUIAutomation,
    page: &IUIAutomationElement,
) -> Option<(IUIAutomationElement, usize)> {
    // SAFETY: reads from the UIA client of the existing foreground lease.
    unsafe {
        let root = a.ElementFromHandle(probe::hwnd(s.hwnd)).ok()?;
        let bars = descendants(a, &root, UIA_StatusBarControlTypeId)?;
        let bar_count = bars.Length().ok()?;
        if !(1..=8).contains(&bar_count) || page.CurrentProcessId().ok()? as u32 != s.pid {
            return None;
        }
        // A shell or overlay can expose its own status bar. Count the unique
        // live selection witness across bars, never guess by traversal order.
        let mut meter = None;
        for j in 0..bar_count {
            let bar = bars.GetElement(j).ok()?;
            if !visible(s, &bar) || bar.CurrentProcessId().ok()? as u32 != s.pid {
                continue;
            }
            for id in [UIA_ButtonControlTypeId, UIA_TextControlTypeId] {
                let list = descendants(a, &bar, id)?;
                let n = list.Length().ok()?;
                if n > 48 {
                    return None;
                }
                for i in 0..n {
                    let e = list.GetElement(i).ok()?;
                    if e.CurrentProcessId().ok()? as u32 != s.pid || !visible(s, &e) {
                        continue;
                    }
                    if let Some(n) = label(&e).and_then(|name| word_total(&name.to_lowercase(), true)) {
                        if meter.is_some() {
                            return None;
                        }
                        meter = Some((e, n));
                    }
                }
            }
        }
        let meter = meter?;
        let combos = descendants(a, &root, UIA_ComboBoxControlTypeId)?;
        let top = page.CurrentBoundingRectangle().ok()?.top;
        for i in 0..combos.Length().ok()?.min(48) {
            let e = combos.GetElement(i).ok()?;
            if e.CurrentProcessId().ok()? as u32 != s.pid || e.CurrentBoundingRectangle().ok()?.top >= top
                || !visible(s, &e) || !label(&e).is_some_and(|x| x.to_lowercase().contains("font size"))
            {
                continue;
            }
            if let Ok(p) = e.GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId) {
                if !p.CurrentIsReadOnly().ok()?.as_bool() && s.current() {
                    return Some(meter);
                }
            }
        }
    }
    None
}

#[cfg(test)]
#[test]
fn selection_requires_a_single_current_word() {
    for label in ["1 of 32 words", "1 / 16 words"] {
        assert!(word_total(label, true).is_some());
    }
    for label in ["1 of 0 words", "2 of 15 words", "1 word", "1 of 5 words remaining"] {
        assert!(word_total(label, true).is_none());
    }
    assert_eq!(word_total("15 words", false), Some(15));
    assert_ne!(word_total("14 words", false), Some(15));
    assert_eq!(word_total("1 of 15 words", false), None);
}

fn reveals_editor(name: &str) -> bool {
    matches!(
        name.to_lowercase().as_str(),
        "full screen" | "full screen (shift for pop-out)" | "expand editor"
    )
}

fn reveal_new_dialog(
    s: &Selection,
    a: &IUIAutomation,
    doc: &IUIAutomationElement,
    text: &str,
    old: Option<&IUIAutomationElement>,
    expect_dialog: bool,
) -> Option<()> {
    unsafe {
        let mut ready = None;
        for _ in probes(if expect_dialog || old.is_some() { 250 } else { 0 }) {
            if !s.current() {
                return None;
            }
            let dialogs = descendants(a, doc, UIA_WindowControlTypeId)?;
            let n = dialogs.Length().ok()?;
            if n > 1 {
                return None;
            }
            if n == 1 {
                let candidate = dialogs.GetElement(0).ok()?;
                if let Some(old) = old
                    && a.CompareElements(old, &candidate).ok()?.as_bool()
                {
                    continue;
                }
                if label(&candidate).is_some() {
                    ready = Some(candidate);
                    break;
                }
            }
        }
        let dialog = ready?;
        let title = label(&dialog)?;
        // A short viewport can replace a minimized, unrelated compose
        // window with a new one. Never expand an earlier user's draft.
        if let Some(previous) = old {
            if !title.eq_ignore_ascii_case("Compose: New Message")
                || a.CompareElements(previous, &dialog).ok()?.as_bool()
            {
                return None;
            }
        }
        let heading = title.split(':').next()?.trim();
        let r = dialog.CurrentBoundingRectangle().ok()?;
        if !heading.eq_ignore_ascii_case(text.trim())
            || !(1..=140).contains(&r.bottom.saturating_sub(r.top))
            || descendants(a, &dialog, UIA_EditControlTypeId)?.Length().ok()? != 0
            || descendants(a, &dialog, UIA_ComboBoxControlTypeId)?.Length().ok()? != 0
        {
            return None;
        }
        let buttons = descendants(a, &dialog, UIA_ButtonControlTypeId)?;
        let count = buttons.Length().ok()?;
        if !(1..=8).contains(&count) {
            return None;
        }
        let mut candidate = None;
        for i in 0..count {
            let button = buttons.GetElement(i).ok()?;
            if label(&button).is_some_and(|name| reveals_editor(&name)) && visible(s, &button) {
                if candidate.is_some() {
                    return None;
                }
                candidate = Some(button);
            }
        }
        let button = candidate?;
        let p = button
            .GetCurrentPatternAs::<IUIAutomationInvokePattern>(UIA_InvokePatternId)
            .ok()?;
        if !reveals_editor(&label(&button)?)
            || !visible(s, &button)
            || label(&dialog)? != title
            || !a.CompareElements(doc, &document(a, &dialog)?).ok()?.as_bool()
            || !s.current()
        {
            return None;
        }
        focus(a, false)?;
        p.Invoke().ok()
    }
}

fn target(min: f64, max: f64, value: f64, percent: bool) -> Option<f64> {
    if !min.is_finite() || !max.is_finite() || !value.is_finite() || max <= min {
        return None;
    }
    if percent && !(0.0..=100.0).contains(&value) {
        return None;
    }
    let x = if percent {
        min + (max - min) * (value / 100.0)
    } else {
        value
    };
    (x.is_finite() && (min..=max).contains(&x)).then_some(x)
}

pub(super) fn perform(
    s: &Selection,
    a: &IUIAutomation,
    step: &Step,
    text: &str,
    expected: Option<u64>,
    opening_editor: bool,
) -> Option<bool> {
    let Some(e) = resolve(s, a, text, step, expected)? else {
        return Some(false);
    };
    let valid = || {
        label(&e).is_some_and(|v| v.to_lowercase() == text.trim().to_lowercase())
            && expected.is_none_or(|id| catalog::identity(s, &e, false) == Some(id))
            && visible(s, &e)
            && focus(a, false).is_some()
            && s.current()
    };
    let verify = |mut read: Box<dyn FnMut() -> bool + '_>| {
        for _ in probes(420) {
            if !s.current() {
                return None;
            }
            if read() {
                return Some(());
            }
        }
        None
    };
    // SAFETY: operations are restricted to supported UIA patterns. Resolve
    // exactly one visible element and recheck the binding before any change.
    unsafe {
        match step {
            Step::SetRange { percent: val, .. } | Step::SetValue { value: val, .. } => {
                let p = range(&e)?;
                let (lo, hi) = (p.CurrentMinimum().ok()?, p.CurrentMaximum().ok()?);
                let relative = matches!(step, Step::SetRange { .. });
                let x = target(lo, hi, *val, relative)?;
                let equal = || p.CurrentValue().is_ok_and(|v| (v - x).abs() <= 1e-6);
                if !valid() {
                    return None;
                }
                if !equal() {
                    p.SetValue(x).ok()?;
                }
                verify(Box::new(equal))
            }
            Step::SetToggle { state, .. } => {
                let p = e
                    .GetCurrentPatternAs::<IUIAutomationTogglePattern>(UIA_TogglePatternId)
                    .ok()?;
                let desired = match state.as_str() {
                    "on" => ToggleState_On,
                    "off" => ToggleState_Off,
                    _ => return None,
                };
                if !valid() {
                    return None;
                }
                let before = p.CurrentToggleState().ok()?;
                if before == ToggleState_Indeterminate {
                    return None;
                }
                if before != desired {
                    p.Toggle().ok()?;
                }
                verify(Box::new(|| p.CurrentToggleState().ok() == Some(desired)))
            }
            Step::Choose { .. } => {
                let p = e
                    .GetCurrentPatternAs::<IUIAutomationSelectionItemPattern>(UIA_SelectionItemPatternId)
                    .ok()?;
                if !valid() {
                    return None;
                }
                if !p.CurrentIsSelected().ok()?.as_bool() {
                    p.Select().ok()?;
                }
                verify(Box::new(|| p.CurrentIsSelected().is_ok_and(|v| v.as_bool())))
            }
            Step::Expand { .. } | Step::Collapse { .. } => {
                let p = e
                    .GetCurrentPatternAs::<IUIAutomationExpandCollapsePattern>(UIA_ExpandCollapsePatternId)
                    .ok()?;
                let open = matches!(step, Step::Expand { .. });
                let desired = if open {
                    ExpandCollapseState_Expanded
                } else {
                    ExpandCollapseState_Collapsed
                };
                if !valid() {
                    return None;
                }
                if p.CurrentExpandCollapseState().ok()? != desired {
                    if open { p.Expand().ok()? } else { p.Collapse().ok()? }
                }
                verify(Box::new(|| p.CurrentExpandCollapseState().ok() == Some(desired)))
            }
            Step::Invoke { .. } => {
                let kind = e.CurrentControlType().ok()?;
                if !invokable(kind) {
                    return None;
                }
                let p = activation(&e)?;
                let expect_dialog = opening_editor
                    || e.CurrentAriaProperties().is_ok_and(|properties| {
                        properties
                            .to_string()
                            .split(';')
                            .any(|v| v.trim().eq_ignore_ascii_case("haspopup=dialog"))
                    });
                let doc = document(a, &e).and_then(|root| {
                    let list = descendants(a, &root, UIA_WindowControlTypeId)?;
                    match list.Length().ok()? {
                        0 => Some((root, None)),
                        1 if text.eq_ignore_ascii_case("Compose") => {
                            let previous = list.GetElement(0).ok()?;
                            let r = previous.CurrentBoundingRectangle().ok()?;
                            let title = label(&previous)?;
                            (title.starts_with("Compose: ")
                                && title != "Compose: New Message"
                                && (1..=140).contains(&r.bottom.saturating_sub(r.top)))
                            .then_some((root, Some(previous)))
                        }
                        _ => None,
                    }
                });
                if !valid() {
                    return None;
                }
                p.run(s)?;
                if let Some((doc, old)) = doc {
                    let _ = reveal_new_dialog(s, a, &doc, text, old.as_ref(), expect_dialog);
                }
                Some(())
            }
            _ => None,
        }
    }?;
    Some(true)
}

/// # Safety
/// The caller holds a live selection and an exclusive byte buffer of length len.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ff_controls(s: *mut Selection, dst: *mut u8, len: usize) -> i32 {
    unsafe { ff_outline(s, dst, len, std::ptr::null(), 0) }
}
/// # Safety
/// Selection and destination are exclusive. The optional filter is UTF-8.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ff_outline(s: *mut Selection, dst: *mut u8, len: usize, query: *const u8, n: usize) -> i32 {
    let Some(s) = (unsafe { s.as_mut() }) else {
        return 0;
    };
    if !init() || dst.is_null() || n > 160 || (n > 0 && query.is_null()) {
        return 0;
    }
    if s.rect == [0; 4] {
        let Some(rect) = s.bounds() else {
            return 0;
        };
        s.rect = rect;
    }
    let filter = if n == 0 {
        String::new()
    } else {
        let Ok(value) = std::str::from_utf8(unsafe { std::slice::from_raw_parts(query, n) }) else {
            return 0;
        };
        value.to_lowercase()
    };
    let Some(bytes) = inventory(s, &filter).and_then(|rows| serde_json::to_vec(&rows).ok()) else {
        return 0;
    };
    if bytes.len() > len || bytes.len() > 8192 || !s.current() {
        return 0;
    }
    unsafe { std::ptr::copy_nonoverlapping(bytes.as_ptr(), dst, bytes.len()) };
    bytes.len() as i32
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn dialog_recovery_excludes_browser_and_confirmation_controls() {
        assert!(reveals_editor("Full screen (Shift for pop-out)"));
        assert!(reveals_editor("Expand editor"));
        for name in [
            "Maximize",
            "Send",
            "Confirm",
            "Exit full screen",
            "Full screen and share",
        ] {
            assert!(!reveals_editor(name));
        }
    }
    #[test]
    fn percentages_use_the_control_range_and_absolute_values_stay_exact() {
        assert_eq!(target(0., 100., 75., true), Some(75.));
        assert_eq!(target(10., 210., 75., true), Some(160.));
        assert_eq!(target(-10., 10., -2., false), Some(-2.));
        for n in [-1., 101., f64::INFINITY, f64::NAN] {
            assert!(target(0., 100., n, true).is_none());
        }
        assert!(target(0., 0., 0., true).is_none());
        assert!(target(5., 9., 4., false).is_none());
    }
    #[test]
    fn readiness_probes_read_immediately_and_stop_when_ready() {
        let mut check = probes(0);
        assert_eq!(check.next(), Some(()));
        assert_eq!(check.next(), None);
        let mut calls = 0;
        assert!(probes(500).any(|_| {
            calls += 1;
            calls == 2
        }));
        assert_eq!(calls, 2);
    }
    #[test]
    fn fallback_activation_is_a_fixed_control_operation() {
        assert!(supported_default(" Press "));
        assert!(supported_default("select"));
        for value in ["", "Run command", "Buy now", "Click this then upload", "Delete", "Send"] {
            assert!(!supported_default(value));
        }
    }
    #[test]
    fn sensitive_controls_do_not_enter_the_catalog() {
        for label in [
            "Password",
            "Passcode",
            "Address bar",
            "Buy now",
            "Place order",
            "Check out",
            "Reset PC",
            "Windows Security",
            "Remove account",
            "Firewall",
            "Install",
        ] {
            assert!(!safe_label(label));
        }
        for label in ["Brightness", "Contrast", "Text size", "Dark theme"] {
            assert!(safe_label(label));
        }
    }
}
