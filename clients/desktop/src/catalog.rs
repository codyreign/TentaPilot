//! One request for the foreground window's actionable descendants. This
//! snapshot is a discovery hint, never authority to operate a control.
//! No field values, document content, handles or automation IDs are cached.
use super::*;
use std::{
    hash::{BuildHasher, RandomState},
    sync::LazyLock,
};
use windows::Win32::{Foundation::RECT, System::Variant::VariantToInt32Array};

// Never give the model raw runtime IDs, screen positions or stable identifiers.
// A recycled element, different window or moved target must be rediscovered.
fn token(s: &Selection, ids: &[i32], rect: RECT) -> Option<u64> {
    static KEY: LazyLock<RandomState> = LazyLock::new(RandomState::new);
    if ids.is_empty() {
        return None;
    }
    let n = KEY.hash_one((
        s.hwnd,
        s.started,
        s.epoch,
        ids,
        [rect.left, rect.top, rect.right, rect.bottom],
    ));
    (n != 0).then_some(n)
}
pub(super) fn identity(s: &Selection, e: &IUIAutomationElement, cached: bool) -> Option<u64> {
    let mut ids = [0; 64];
    let mut n = 0;
    unsafe {
        let (raw, r) = if cached {
            (property(e, UIA_RuntimeIdPropertyId)?, e.CachedBoundingRectangle().ok()?)
        } else {
            (
                e.GetCurrentPropertyValueEx(UIA_RuntimeIdPropertyId, true).ok()?,
                e.CurrentBoundingRectangle().ok()?,
            )
        };
        VariantToInt32Array(&raw, &mut ids, &mut n).ok()?;
        token(s, ids.get(..n as usize)?, r)
    }
}

const PATTERNS: [UIA_PROPERTY_ID; 5] = [
    UIA_IsInvokePatternAvailablePropertyId,
    UIA_IsRangeValuePatternAvailablePropertyId,
    UIA_IsSelectionItemPatternAvailablePropertyId,
    UIA_IsTogglePatternAvailablePropertyId,
    UIA_IsExpandCollapsePatternAvailablePropertyId,
];
const GROUPS: [UIA_CONTROLTYPE_ID; 8] = [
    UIA_GroupControlTypeId,
    UIA_ToolBarControlTypeId,
    UIA_MenuControlTypeId,
    UIA_TabItemControlTypeId,
    UIA_ListControlTypeId,
    UIA_TreeControlTypeId,
    UIA_PaneControlTypeId,
    UIA_MenuBarControlTypeId,
];

fn snapshot(a: &IUIAutomation, root: &IUIAutomationElement) -> Option<IUIAutomationElement> {
    // Build a filtered raw view, independent of IsControlElement and
    // framework class names. Group nodes preserve the navigable path.
    unsafe {
        let mut roles = Vec::new();
        for prop in PATTERNS {
            roles.push(Some(a.CreatePropertyCondition(prop, &VARIANT::from(true)).ok()?));
        }
        for id in GROUPS.into_iter().chain(INVOKABLE).chain([UIA_TextControlTypeId]) {
            roles.push(Some(
                a.CreatePropertyCondition(UIA_ControlTypePropertyId, &VARIANT::from(id.0))
                    .ok()?,
            ));
        }
        let mut filter = a.CreateOrConditionFromNativeArray(&roles).ok()?;
        for (id, value) in [
            (UIA_IsOffscreenPropertyId, false),
            (UIA_IsPasswordPropertyId, false),
            (UIA_IsEnabledPropertyId, true),
        ] {
            let cond = a.CreatePropertyCondition(id, &VARIANT::from(value)).ok()?;
            filter = a.CreateAndCondition(&filter, &cond).ok()?;
        }
        let request = a.CreateCacheRequest().ok()?;
        request.SetTreeFilter(&filter).ok()?;
        request.SetTreeScope(TreeScope_Subtree).ok()?;
        request.SetAutomationElementMode(AutomationElementMode_None).ok()?;
        // RuntimeId is implicit on many providers. A rejected redundant
        // request should not disable ordinary label-based discovery.
        let _ = request.AddProperty(UIA_RuntimeIdPropertyId);
        for id in PATTERNS.into_iter().chain([
            UIA_NamePropertyId,
            UIA_LegacyIAccessibleDefaultActionPropertyId,
            UIA_ControlTypePropertyId,
            UIA_BoundingRectanglePropertyId,
            UIA_IsPasswordPropertyId,
            UIA_IsEnabledPropertyId,
            UIA_IsOffscreenPropertyId,
            UIA_RangeValueMinimumPropertyId,
            UIA_RangeValueMaximumPropertyId,
            UIA_RangeValueValuePropertyId,
            UIA_RangeValueIsReadOnlyPropertyId,
            UIA_ToggleToggleStatePropertyId,
            UIA_SelectionItemIsSelectedPropertyId,
            UIA_ExpandCollapseExpandCollapseStatePropertyId,
        ]) {
            request.AddProperty(id).ok()?;
        }
        root.BuildUpdatedCache(&request).ok()
    }
}

fn property(e: &IUIAutomationElement, id: UIA_PROPERTY_ID) -> Option<VARIANT> {
    unsafe { e.GetCachedPropertyValueEx(id, true) }.ok()
}
fn flag(e: &IUIAutomationElement, id: UIA_PROPERTY_ID) -> bool {
    property(e, id).is_some_and(|v| bool::try_from(&v) == Ok(true))
}
fn row(e: &IUIAutomationElement, label: &str) -> Option<Value> {
    if flag(e, UIA_IsRangeValuePatternAvailablePropertyId) && !flag(e, UIA_RangeValueIsReadOnlyPropertyId) {
        let number = |id| f64::try_from(&property(e, id)?).ok().filter(|n| n.is_finite());
        return Some(
            json!({"kind":"range","label":label,"min":number(UIA_RangeValueMinimumPropertyId)?,
            "max":number(UIA_RangeValueMaximumPropertyId)?,"current":number(UIA_RangeValueValuePropertyId)?}),
        );
    }
    if flag(e, UIA_IsTogglePatternAvailablePropertyId) {
        let n = i32::try_from(&property(e, UIA_ToggleToggleStatePropertyId)?).ok()?;
        return Some(json!({"kind":"toggle","label":label,"state":match n{0=>"off",1=>"on",_=>"mixed"}}));
    }
    if flag(e, UIA_IsSelectionItemPatternAvailablePropertyId) {
        let selected = bool::try_from(&property(e, UIA_SelectionItemIsSelectedPropertyId)?).ok()?;
        return Some(json!({"kind":"option","label":label,"selected":selected}));
    }
    if flag(e, UIA_IsExpandCollapsePatternAvailablePropertyId) {
        let state = i32::try_from(&property(e, UIA_ExpandCollapseExpandCollapseStatePropertyId)?).ok()?;
        return Some(json!({"kind":"group","label":label,"expanded":state==ExpandCollapseState_Expanded.0}));
    }
    if invokable(unsafe { e.CachedControlType() }.ok()?)
        && (flag(e, UIA_IsInvokePatternAvailablePropertyId)
            || property(e, UIA_LegacyIAccessibleDefaultActionPropertyId)
                .and_then(|v| windows::core::BSTR::try_from(&v).ok())
                .is_some_and(|v| supported_default(&v.to_string())))
    {
        return Some(json!({"kind":"button","label":label}));
    }
    None
}

// A named numeric readout is often the only effect of pressing a button.
// Do not export document paragraphs, field values, identifiers or bare numbers.
fn readout(name: &str) -> bool {
    let Some((label, value)) = name.rsplit_once(" is ").or_else(|| name.rsplit_once(": ")) else {
        return false;
    };
    let lower = label.to_ascii_lowercase();
    !label.is_empty()
        && label.len() <= 32
        && label.chars().all(|c| c.is_alphabetic() || c == ' ')
        && !["code", "pin", "card", "phone", "account", "address", "secret", "key", "id ", "number"]
            .iter().any(|needle| lower.contains(needle))
        && !lower.ends_with("id")
        && (1..=16).contains(&value.len())
        && (1..=8).contains(&value.bytes().filter(u8::is_ascii_digit).count())
        && value.chars().all(|c| c.is_ascii_digit() || ".,-−+:% ".contains(c))
}

fn rank(filter: &str, name: &str, path: &[String], kind: &str) -> Option<usize> {
    let lower = name.to_lowercase();
    if !safe_label(name) {
        return None;
    }
    if filter.is_empty() {
        return Some(match kind {
            "readout" => 0,
            "button" if path.is_empty() => 5,
            "button" => 4,
            _ => 3,
        });
    }
    if lower == filter {
        return Some(0);
    }
    if lower.contains(filter) {
        return Some(1);
    }
    if kind == filter || path.iter().any(|s| s.to_lowercase().contains(filter)) {
        return Some(2);
    }
    // Match terms across the label, role and named ancestors. This only
    // broadens discovery. Dispatch still requires the exact live label.
    if filter.split_whitespace().count() > 1
        && filter
            .split_whitespace()
            .all(|word| lower.contains(word) || kind == word || path.iter().any(|s| s.to_lowercase().contains(word)))
    {
        return Some(3);
    }
    None
}

fn compact(mut matches: Vec<(usize, Value)>, out: &mut Vec<Value>) {
    // Apply the token and wire limits after searching the full local tree.
    // Keep a small physical panel intact rather than clipping its last row.
    let limit = if matches.len() + out.len() <= 36 && matches.iter().any(|(_,v)| v["kind"] == "readout") {
        36
    } else {
        24
    };
    matches.sort_by_key(|(score, _)| *score);
    let mut size = serde_json::to_vec(out).map_or(8192, |v| v.len());
    for (_, v) in matches {
        if out.len() >= limit {
            break;
        }
        // Composite widgets may expose a child edit and its parent with
        // the same accessible name. Their patterns and live IDs differ.
        if v["kind"] == "readout"
            && out.iter().any(|old| old["kind"] == "field" && old["label"] == v["label"])
        {
            continue;
        }
        let extra = serde_json::to_vec(&v).map_or(8192, |b| b.len() + 1);
        if size + extra <= 8192 {
            out.push(v);
            size += extra;
        }
    }
}

pub(super) fn discover(
    s: &Selection,
    a: &IUIAutomation,
    root: &IUIAutomationElement,
    filter: &str,
    out: &mut Vec<Value>,
) -> Option<()> {
    if !s.current() {
        return None;
    }
    let tree = snapshot(a, root)?;
    let mut stack = vec![(tree, Vec::<String>::new(), true)];
    let mut matches = Vec::new();
    let mut scanned = 0;
    while let Some((e, mut path, is_root)) = stack.pop() {
        if scanned % 32 == 0 && !s.current() {
            return None;
        }
        scanned += 1;
        // Only cached property access below. Never walk out of this window.
        unsafe {
            if !is_root {
                if e.CachedIsPassword().ok()?.as_bool()
                    || !e.CachedIsEnabled().ok()?.as_bool()
                    || e.CachedIsOffscreen().ok()?.as_bool()
                {
                    continue;
                }
                let label = e.CachedName().ok()?.to_string();
                let label = label.trim();
                let kind = e.CachedControlType().ok()?;
                if !label.is_empty() && safe_label(label) {
                    let entry = if kind == UIA_TextControlTypeId {
                        readout(label).then(|| json!({"kind":"readout","label":label}))
                    } else {
                        row(&e, label)
                    };
                    if let Some(mut v) = entry
                        && let Some(score) = rank(filter, label, &path, v["kind"].as_str()?)
                        && visible_rect(s, e.CachedBoundingRectangle().ok()?)
                    {
                        if !path.is_empty() {
                            v["in"] = json!(&path);
                        }
                        if kind != UIA_TextControlTypeId && let Some(id) = identity(s, &e, true) {
                            v["_local"] = json!(id);
                        }
                        matches.push((score, v));
                    }
                    if GROUPS.contains(&kind) && label.len() <= 64 && !path.iter().any(|t| t == label) {
                        if path.len() == 3 {
                            path.remove(0);
                        }
                        path.push(label.to_owned());
                    }
                }
            }
            if let Ok(kids) = e.GetCachedChildren() {
                for i in (0..kids.Length().ok()?).rev() {
                    stack.push((kids.GetElement(i).ok()?, path.clone(), false));
                }
            }
        }
    }
    focus(a, false)?;
    if !s.current() {
        return None;
    }
    compact(matches, out);
    Some(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn same_label_can_offer_independent_control_patterns() {
        let mut out = vec![json!({"kind":"field","label":"Scale","_local":41})];
        let rows = vec![
            (0, json!({"kind":"group","label":"Scale","expanded":false,"_local":42})),
            (0, json!({"kind":"readout","label":"Scale"})),
        ];
        compact(rows, &mut out);
        assert_eq!(out.len(), 2);
        assert_eq!(out[0]["_local"], 41);
        assert_eq!(out[1]["_local"], 42);
        assert_eq!(out[1]["kind"], "group");
    }

    #[test]
    fn small_panel_keeps_its_readout_and_complete_groups() {
        assert!(readout("Elapsed: 02:30"));
        assert!(readout("Level is −72.5%"));
        for label in ["123", "Address is 12", "Code is 5541", "PIN: 5432", "User ID: 3",
                      "Title: private note", "Number: 5551234567"] {
            assert!(!readout(label));
        }
        let mut rows: Vec<_> = (0..30).map(|i| (4, json!({"kind":"button","label":i.to_string()}))).collect();
        rows.push((0,json!({"kind":"readout","label":"Count is 5"})));
        let mut out=Vec::new();
        compact(rows, &mut out);
        assert_eq!(out.len(),31);
        assert_eq!(out[0]["kind"],"readout");
    }
    #[test]
    fn compact_web_fixture_payloads() {
        // Same synthetic page and query for both payloads. Only count
        // UTF-8 JSON bytes here, not tokens or end-to-end latency.
        for (name, count, query, matched) in [
            ("form", 30, "profile preferences", 1),
            ("dashboard", 400, "northern legend", 1),
            ("canvas", 12, "rotate selection", 0),
        ] {
            let mut page = Vec::new();
            let mut hits = Vec::new();
            for i in 0..count {
                let (label, group, kind) = match name {
                    "form" => (
                        if i == count - 1 { "Preferences" } else { "Details" },
                        "Profile",
                        "group",
                    ),
                    "dashboard" => (
                        "Legend",
                        if i == count - 1 {
                            "Northern region"
                        } else {
                            "Southern region"
                        },
                        "toggle",
                    ),
                    _ => ("Layer", "Drawing", "option"),
                };
                let path = vec![group.to_owned(), format!("Panel {i}")];
                let row = json!({"kind":kind,"label":label,"in":path,"ref":format!("c1_{}",i+1)});
                if let Some(rank) = rank(query, label, &path, kind) {
                    hits.push((rank, row.clone()));
                }
                page.push(row);
            }
            let mut out = vec![];
            compact(hits, &mut out);
            assert_eq!(out.len(), matched);
            if matched > 0 {
                assert_eq!(out.first(), page.last());
            }
            let full = serde_json::to_vec(&page).unwrap().len();
            let filtered = serde_json::to_vec(&out).unwrap().len();
            assert!(filtered < full);
            println!("Fixture {name} controls {count} hits {matched} full_bytes {full} filtered_bytes {filtered}");
        }
    }
    #[test]
    fn reference_requires_original_bounds_identity_and_window() {
        let s = Selection {
            hwnd: 1,
            pid: 4,
            started: 12,
            epoch: 2,
            rect: [0, 0, 900, 800],
            pixels: [0; 2],
        };
        let rect = RECT {
            left: 30,
            top: 40,
            right: 90,
            bottom: 60,
        };
        let a = token(&s, &[7, 3, 2], rect).unwrap();
        assert_eq!(Some(a), token(&s, &[7, 3, 2], rect));
        assert_ne!(Some(a), token(&s, &[7, 3, 3], rect));
        assert_ne!(Some(a), token(&s, &[7, 3, 2], RECT { top: 41, ..rect }));
        assert_ne!(Some(a), token(&Selection { epoch: 3, ..s }, &[7, 3, 2], rect));
        assert_eq!(None, token(&s, &[], rect));
    }
    #[test]
    fn search_combines_terms_from_different_levels_without_guessing() {
        let group = vec!["Frame settings".into(), "Styles".into()];
        assert!(rank("frame fill", "Fill color", &group, "button").is_some());
        assert!(rank("fill button", "Fill color", &group, "button").is_some());
        assert!(rank("file fill", "Fill color", &group, "button").is_none());
    }
    #[test]
    fn deep_matching_precedes_the_model_page_limit() {
        let path = vec!["Format".into(), "Typography".into()];
        assert_eq!(rank("typography", "Spacing", &path, "range"), Some(2));
        assert_eq!(rank("range", "Spacing", &path, "range"), Some(2));
        assert_eq!(rank("spacing", "Spacing", &path, "range"), Some(0));
        assert_eq!(rank("", "Saved passwords", &path, "button"), None);
        let mut rows: Vec<_> = (0..650)
            .map(|i| (2, json!({"kind":"button","label":format!("Item {i}")})))
            .collect();
        rows.push((0, json!({"kind":"range","label":"Spacing","in":path})));
        let mut out = Vec::new();
        compact(rows, &mut out);
        assert_eq!(out.len(), 24);
        assert_eq!(out[0]["label"], "Spacing");
        assert!(serde_json::to_vec(&out).unwrap().len() <= 8192);
    }
}
