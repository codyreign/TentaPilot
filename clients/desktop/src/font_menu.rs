//! A control's role, supported operations and live state decide how to
//! activate it. Never select by position, site, class name or CSS selector.
use super::*;
use std::cell::Cell;
use std::collections::HashSet;

#[repr(i32)]
#[derive(Clone, Copy)]
pub(super) enum Stage {
    Idle,
    Editor,
    Split,
    Read,
    Selection,
    Picker,
    Opening,
    Options,
    Palette,
    Applying,
    Verify,
    Verified,
}

thread_local! {
    static STAGE: Cell<Stage> = const { Cell::new(Stage::Idle) };
    static POINTER: Cell<bool> = const { Cell::new(false) };
}
pub(super) fn begin() {
    STAGE.set(Stage::Idle);
    POINTER.set(false);
}
pub(super) fn stage(value: Stage) {
    STAGE.set(value);
}

// Read on the worker thread immediately after ff_edit. No strings,
// field data or control identifiers cross the diagnostic boundary.
#[unsafe(no_mangle)]
pub extern "C" fn ff_format_stage() -> i32 {
    STAGE.get() as i32 + if POINTER.get() { 256 } else { 0 }
}

fn caption(actual: &str) -> String {
    let normalized = actual.replace(
        [
            '\u{202a}', '\u{202b}', '\u{202c}', '\u{200e}', '\u{200f}', '\u{2066}', '\u{2067}', '\u{2069}',
        ],
        "",
    );
    let mut s = normalized.split_whitespace().collect::<Vec<_>>().join(" ");
    if let Some((name, suffix)) = s.rsplit_once(" (")
        && let Some(tag) = suffix.strip_suffix(')')
    {
        let lower = tag.to_lowercase();
        if matches!(lower.as_str(), "selected" | "checked" | "current")
            || ["ctrl", "alt", "shift", "cmd", "control", "⌘"]
                .iter()
                .any(|prefix| lower.starts_with(prefix))
        {
            s = name.trim().to_owned();
        }
    }
    s.trim_matches(['✓', '✔', ' ']).to_owned()
}

pub(super) fn font_label(actual: &str, name: &str) -> bool {
    let clean = caption(actual);
    if clean.eq_ignore_ascii_case(name) {
        return true;
    }
    if name != "Font" {
        return false;
    }
    let lower = clean.to_lowercase();
    for title in ["font", "font family", "font name", "typeface", "font face"] {
        if lower == title {
            return true;
        }
        if let Some(rest) = lower.strip_prefix(title)
            && let Some(face) = rest.trim().strip_prefix([':', '–', '—', ','])
            && font_surface::installed().contains(&passages::family(face.trim()))
        {
            return true;
        }
    }
    false
}

const PICKERS: &[UIA_CONTROLTYPE_ID] = &[
    UIA_ButtonControlTypeId,
    UIA_SplitButtonControlTypeId,
    UIA_ComboBoxControlTypeId,
    UIA_ListControlTypeId,
    UIA_MenuItemControlTypeId,
    UIA_CustomControlTypeId,
];
const CHOICES: &[UIA_CONTROLTYPE_ID] = &[
    UIA_RadioButtonControlTypeId,
    UIA_MenuItemControlTypeId,
    UIA_ListItemControlTypeId,
    UIA_ButtonControlTypeId,
    UIA_CheckBoxControlTypeId,
    UIA_CustomControlTypeId,
];

// Query roles and visibility together. Read candidate names in a batch,
// then recheck only the matches through live accessibility properties.
fn candidates(
    a: &IUIAutomation,
    root: &IUIAutomationElement,
    kinds: &[UIA_CONTROLTYPE_ID],
) -> Option<IUIAutomationElementArray> {
    unsafe {
        let props = kinds
            .iter()
            .map(|k| {
                a.CreatePropertyCondition(UIA_ControlTypePropertyId, &VARIANT::from(k.0))
                    .ok()
                    .map(Some)
            })
            .collect::<Option<Vec<_>>>()?;
        let mut filter = a.CreateOrConditionFromNativeArray(&props).ok()?;
        for (id, v) in [
            (UIA_IsOffscreenPropertyId, false),
            (UIA_IsEnabledPropertyId, true),
            (UIA_IsPasswordPropertyId, false),
        ] {
            let c = a.CreatePropertyCondition(id, &VARIANT::from(v)).ok()?;
            filter = a.CreateAndCondition(&filter, &c).ok()?;
        }
        if let Ok(cache) = a.CreateCacheRequest()
            && cache.AddProperty(UIA_NamePropertyId).is_ok()
            && let Ok(items) = root.FindAllBuildCache(TreeScope_Descendants, &filter, &cache)
        {
            return Some(items);
        }
        root.FindAll(TreeScope_Descendants, &filter).ok()
    }
}

fn matching(
    s: &Selection,
    a: &IUIAutomation,
    root: &IUIAutomationElement,
    kinds: &[UIA_CONTROLTYPE_ID],
    accept: impl Fn(&str) -> bool,
) -> Option<Vec<(String, IUIAutomationElement)>> {
    if !s.current() {
        return None;
    }
    let mut hits = Vec::new();
    let nodes = candidates(a, root, kinds)?;
    unsafe {
        for i in 0..nodes.Length().ok()? {
            if i % 32 == 0 && !s.current() {
                return None;
            }
            let e = nodes.GetElement(i).ok()?;
            if let Ok(raw) = e.CachedName() {
                let name = raw.to_string();
                if !name.trim().is_empty() && !accept(&name) {
                    continue;
                }
            }
            if let Some(name) = label(&e)
                && accept(&name)
                && visible(s, &e)
            {
                hits.push((caption(&name), e));
            }
        }
    }
    s.current().then_some(hits)
}

pub(super) fn font_control(
    s: &Selection,
    a: &IUIAutomation,
    root: &IUIAutomationElement,
    name: &str,
) -> Option<IUIAutomationElement> {
    if !allowed(name) {
        return None;
    }
    let mut hits = matching(s, a, root, if name == "Font" { PICKERS } else { CHOICES }, |v| {
        font_label(v, name)
    })?;
    if hits.len() != 1 {
        return None;
    }
    Some(hits.pop()?.1)
}

pub(super) fn choices(
    s: &Selection,
    a: &IUIAutomation,
    root: &IUIAutomationElement,
    names: &HashSet<String>,
) -> Option<Vec<String>> {
    let hits = matching(s, a, root, CHOICES, |v| {
        let face = caption(v);
        face.len() <= 72
            && face.chars().all(|c| c.is_alphanumeric() || matches!(c, ' ' | '-'))
            && names.contains(&passages::family(&face))
            && allowed(&face)
    })?;
    let mut labels: Vec<_> = hits.into_iter().map(|(name, _)| name).collect();
    let mut seen = HashSet::new();
    let duplicates = labels
        .iter()
        .map(|s| s.to_lowercase())
        .filter(|s| !seen.insert(s.clone()))
        .collect::<HashSet<_>>();
    labels.retain(|v| !duplicates.contains(&v.to_lowercase()));
    Some(labels)
}

pub(super) fn show_formatting(s: &Selection, a: &IUIAutomation, root: &IUIAutomationElement) -> Option<()> {
    let mut hits = matching(
        s,
        a,
        root,
        &[
            UIA_GroupControlTypeId,
            UIA_ButtonControlTypeId,
            UIA_CheckBoxControlTypeId,
            UIA_SplitButtonControlTypeId,
            UIA_CustomControlTypeId,
        ],
        |v| {
            matches!(
                caption(v).to_lowercase().as_str(),
                "formatting options"
                    | "show formatting"
                    | "show formatting options"
                    | "show formatting toolbar"
                    | "text formatting"
            )
        },
    )?;
    let mut unique = None;
    unsafe {
        for (name, node) in hits.drain(..) {
            let button = if node.CurrentControlType().ok()? == UIA_GroupControlTypeId {
                let children = descendants(a, &node, UIA_ButtonControlTypeId)?;
                if children.Length().ok()? != 1 {
                    continue;
                }
                children.GetElement(0).ok()?
            } else {
                node
            };
            if let Some(ref prior) = unique {
                if a.CompareElements(prior, &button).ok()?.as_bool() {
                    continue;
                }
                return None;
            }
            if let Ok(toggle) = button.GetCurrentPatternAs::<IUIAutomationTogglePattern>(UIA_TogglePatternId) {
                if toggle.CurrentToggleState().ok()? != ToggleState_Off {
                    return None;
                }
            } else if !name.to_lowercase().starts_with("show ") {
                continue;
            }
            unique = Some(button);
        }
        let control = unique?;
        if !s.current() || !visible(s, &control) {
            return None;
        }
        inspect(&control, false, true)?;
        if let Ok(toggle) = control.GetCurrentPatternAs::<IUIAutomationTogglePattern>(UIA_TogglePatternId) {
            if toggle.CurrentToggleState().ok()? != ToggleState_Off || !s.current() {
                return None;
            }
            return toggle.Toggle().ok();
        }
        activate_font_control(s, a, &control, &label(&control)?, true)
    }
}

pub(super) fn expanded(e: &IUIAutomationElement) -> bool {
    unsafe {
        e.GetCurrentPatternAs::<IUIAutomationExpandCollapsePattern>(UIA_ExpandCollapsePatternId)
            .and_then(|p| p.CurrentExpandCollapseState())
            .is_ok_and(|v| v == ExpandCollapseState_Expanded)
    }
}

pub(super) fn activate_font_control(
    s: &Selection,
    a: &IUIAutomation,
    e: &IUIAutomationElement,
    name: &str,
    menu: bool,
) -> Option<()> {
    if !visible(s, e) || !font_label(&label(e)?, name) || !s.current() {
        return None;
    }
    // Once a method has been dispatched, do not try another method on
    // uncertain input. Only missing methods permit geometric activation.
    unsafe {
        if menu && let Ok(p) = e.GetCurrentPatternAs::<IUIAutomationExpandCollapsePattern>(UIA_ExpandCollapsePatternId)
        {
            let state = p.CurrentExpandCollapseState().ok()?;
            if state == ExpandCollapseState_Expanded {
                return Some(());
            }
            if state == ExpandCollapseState_Collapsed && s.current() {
                return p.Expand().ok();
            }
        }
        if let Some(method) = activation(e) {
            return method.run(s);
        }
        if !menu
            && let Ok(item) = e.GetCurrentPatternAs::<IUIAutomationSelectionItemPattern>(UIA_SelectionItemPatternId)
        {
            return s.current().then(|| item.Select().ok())?;
        }
        POINTER.set(true);
        click_format(s, a, e)
    }
}
