//! Work only with exact byte ranges of the original text. Hard breaks can
//! divide a single logical item, so a passage may need several selections.
use std::collections::HashSet;

// Keep leading/trailing whitespace outside the selection. Ordinals are
// one based. Exact phrases handle punctuation that is linguistically ambiguous.
pub(super) fn sentence(source: &str, wanted: usize) -> Option<(usize, usize)> {
    let mut start = None;
    let mut n = 0;
    for (i, ch) in source.char_indices() {
        if start.is_none() && !ch.is_whitespace() {
            start = Some(i);
        }
        let Some(left) = start else { continue };
        let end = i + ch.len_utf8();
        let line = ch == '\r' || ch == '\n';
        if !line
            && end < source.len()
            && !(matches!(ch, '.' | '?' | '!' | '。' | '！' | '？') && source[end..].starts_with(char::is_whitespace))
        {
            continue;
        }
        let word = source[left..end].split_whitespace().next_back()?;
        if ch == '.'
            && end < source.len()
            && matches!(
                word.to_ascii_lowercase().as_str(),
                "mr." | "mrs." | "dr." | "ms." | "e.g." | "i.e." | "prof."
            )
        {
            continue;
        }
        n += 1;
        if n == wanted {
            return Some((left, left + source[left..end].trim_end().len()));
        }
        start = None;
    }
    None
}

pub(super) type Span = (usize, usize);
type Passage = Vec<Span>;

fn marker(line: &str) -> Option<usize> {
    let first = line.split_whitespace().next()?;
    if matches!(first, "•" | "●" | "◦" | "▪" | "-" | "*" | "–" | "—") {
        return Some(0);
    }
    let n = first
        .strip_suffix('.')
        .or_else(|| first.strip_suffix(')'))?
        .trim_start_matches('(');
    if n.is_empty() || n.len() > 3 || !n.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    n.parse().ok().filter(|v| *v > 0)
}

fn question(line: &str) -> bool {
    // Quotation marks or emoji after the final punctuation are still
    // part of the original range, but do not change the line boundary.
    line.trim_end_matches(|c: char| !c.is_alphanumeric() && !matches!(c, '?' | '？' | '.' | '。' | '!' | '！'))
        .ends_with(['?', '？'])
}

pub(super) fn ranges(source: &str, unit: &str, expected: Option<usize>) -> Option<Vec<Passage>> {
    grouped(source, unit, expected, false)
}

// A position selects a whole logical group, even when it spans lines.
// Read every range before input. A mixed/unreadable state cannot be toggled.
pub(super) fn style_pattern(
    groups: &[Passage], first: usize, stride: usize,
    read: impl Fn(Span) -> Option<bool>, apply: impl Fn(Span) -> Option<()>,
) -> i32 {
    if !(2..=100).contains(&groups.len()) || !(1..=groups.len()).contains(&first)
        || !(1..=100).contains(&stride) || groups.iter().any(Vec::is_empty) {
        return -5;
    }
    let mut checks = Vec::new();
    for (i, group) in groups.iter().enumerate() {
        let chosen = i + 1 >= first && (i + 1 - first) % stride == 0;
        for &span in group {
            let Some(before) = read(span) else { return -5 };
            checks.push((span, before, chosen));
        }
    }
    for &(span, before, chosen) in &checks {
        if chosen && !before && (read(span) != Some(false) || apply(span).is_none() || read(span) != Some(true)) {
            return -2;
        }
    }
    if checks.iter().all(|&(span, before, chosen)| read(span) == Some(chosen || before)) {
        groups.len() as i32
    } else {
        -2
    }
}

pub(super) fn item(source: &str, number: usize) -> Option<Passage> {
    let groups = grouped(source, "items", None, true)?;
    let label = |group: &Passage| {
        let &(a, b) = group.first()?;
        marker(&source[a..b])
    };
    // A printed number survives removal of earlier entries. Never fall
    // back to a shifted position if that number is no longer present.
    if label(groups.first()?).is_some_and(|n| n > 0) {
        groups.into_iter().find(|group| label(group) == Some(number))
    } else {
        groups.into_iter().nth(number.checked_sub(1)?)
    }
}

// Plan a zero-width insertion from the current list. Printed labels are
// stable identities. An unnumbered list uses the current 1-based position.
pub(super) fn insertion(source: &str, number: usize, value: &str) -> Option<(usize, String)> {
    let groups = grouped(source, "items", None, true)?;
    if !(1..=100).contains(&number) || value.trim().is_empty() || value.contains(['\r', '\n', '\u{2028}', '\u{2029}']) {
        return None;
    }
    let line = |i: usize| {
        let (a, b) = groups[i][0];
        &source[a..b]
    };
    let label = |i: usize| marker(line(i)).unwrap_or(0);
    let numbered = label(0) > 0;
    let slot = if numbered {
        let pos = (0..groups.len()).find(|&i| label(i) >= number).unwrap_or(groups.len());
        if (pos > 0 && label(pos - 1) + 1 != number)
            || (pos < groups.len() && label(pos) != number + 1)
            || (pos == 0 && number != 1)
        {
            return None;
        }
        pos
    } else {
        number - 1
    };
    if slot > groups.len() {
        return None;
    }
    let sample = line(slot.min(groups.len() - 1));
    let mut body = value.trim();
    if let Some(n) = marker(body) {
        if (n != 0 && n != number) || (n == 0 && numbered) {
            return None;
        }
        body = body.split_once(char::is_whitespace)?.1.trim_start();
    }
    if body.is_empty() || marker(body).is_some() {
        return None;
    }
    let token = sample.split_whitespace().next()?;
    let prefix = match marker(sample) {
        Some(0) => format!("{token} "),
        Some(_) => format!("{}{}{} ", if token.starts_with('(') { "(" } else { "" }, number, token.chars().last()?),
        None => String::new(),
    };
    let end = |i: usize| groups[i].last().unwrap().1;
    let pair = slot.clamp(1, groups.len() - 1);
    let gap = &source[end(pair - 1)..groups[pair][0].0];
    if !gap.trim().is_empty() || gap.len() > 48 || !gap.contains(['\r', '\n', '\u{2028}', '\u{2029}']) {
        return None;
    }
    if slot == groups.len() {
        Some((end(slot - 1), format!("{gap}{prefix}{body}")))
    } else {
        Some((groups[slot][0].0, format!("{prefix}{body}{gap}")))
    }
}

fn grouped(source: &str, unit: &str, expected: Option<usize>, allow_gaps: bool) -> Option<Vec<Passage>> {
    let mut groups: Vec<Passage> = Vec::new();
    if unit == "sentences" {
        for n in 1..=101 {
            let Some(span) = sentence(source, n) else { break };
            groups.push(vec![span]);
        }
    } else {
        let mut lines = Vec::new();
        let mut p = 0;
        let mut gap = true;
        for raw in source.split_inclusive(['\r', '\n', '\u{2028}', '\u{2029}']) {
            let body = raw.trim();
            let start = p + raw.len() - raw.trim_start().len();
            let crlf = raw == "\n" && source[..p].ends_with('\r');
            p += raw.len();
            if crlf {
                continue;
            }
            if body.is_empty() {
                gap = true;
                continue;
            }
            if unit == "items" && body == "--" {
                break;
            }
            lines.push(((start, start + body.len()), gap, marker(body)));
            gap = false;
        }
        let marks: Vec<_> = lines.iter().filter_map(|row| row.2).collect();
        let list = unit == "items" && marks.len() >= 2;
        if list
            && !marks
                .windows(2)
                .all(|w| (w[0] == 0 && w[1] == 0) ||
                    (w[0] > 0 && w[1] > w[0] && (allow_gaps || w[1] == w[0] + 1)))
        {
            return None;
        }
        if unit == "items" && !list {
            if lines.first().is_some_and(|&((l, r), _, _)| source[l..r].ends_with(':')) {
                lines.remove(0);
            }
            if marks.len() == 1 {
                return None;
            }
        }
        let blocks = lines.iter().skip(1).any(|row| row.1);
        // Accessibility providers can insert an extra break between
        // every paragraph. Uniform question/answer pairs still belong
        // together even after the first removal introduced a gap.
        let pairs = unit == "items"
            && lines.len() >= 4
            && lines.len() % 2 == 0
            && lines
                .iter()
                .enumerate()
                .all(|(i, &((l, r), _, mark))| {
                    let first = i % 2 == 0;
                    question(&source[l..r]) == first && (!list || mark.is_some() == first)
                });
        for (i, (span, gap, mark)) in lines.into_iter().enumerate() {
            let start = if pairs {
                i % 2 == 0
            } else if list {
                if mark.is_none() && groups.is_empty() {
                    continue;
                }
                // An unnumbered block after a list is not part of the last item.
                if gap && mark.is_none() {
                    break;
                }
                mark.is_some()
            } else {
                i == 0 || gap || unit == "lines" || (unit == "items" && !blocks)
            };
            if start {
                groups.push(Vec::new());
            }
            groups.last_mut()?.push(span);
        }
        if list && groups.len() != marks.len() {
            return None;
        }
    }
    ((2..=100).contains(&groups.len()) && expected.is_none_or(|n| n == groups.len())).then_some(groups)
}

// Compare families, not localized quoting, fallback lists or menu aliases.
pub(super) fn family(label: &str) -> String {
    let name = label
        .split(',')
        .next()
        .unwrap_or_default()
        .trim()
        .trim_matches(['"', '\''])
        .to_lowercase();
    match name.as_str() {
        "sans serif" | "sans-serif" => "arial".into(),
        "serif" => "times new roman".into(),
        "fixed width" | "monospace" => "courier new".into(),
        _ => name,
    }
}

pub(super) trait Surface {
    // None means an unreadable range. Mixed fonts can be empty on preflight.
    fn read(&self, span: Span) -> Option<String>;
    fn options(&self, first: Span) -> Option<Vec<String>>;
    fn apply(&self, span: Span, label: &str, menu_open: bool) -> Option<()>;
    fn close_menu(&self);
}

fn palette(labels: Vec<String>, existing: &[HashSet<String>]) -> Option<Vec<String>> {
    let mut used = HashSet::new();
    let mut free: Vec<String> = labels
        .into_iter()
        .filter(|l| !l.is_empty() && used.insert(family(l)))
        .collect();
    if free.len() < existing.len() {
        return None;
    }
    // Prefer to visibly change every passage, even when a menu starts with
    // the current default. A previous choice can free the last needed face.
    let mut chosen: Vec<String> = Vec::new();
    for (i, old) in existing.iter().enumerate() {
        if let Some(n) = free.iter().position(|v| !old.contains(&family(v))) {
            chosen.push(free.remove(n));
        } else {
            let mut v = free.remove(0);
            if let Some(j) = (0..i).find(|&j| !old.contains(&family(&chosen[j])) && !existing[j].contains(&family(&v)))
            {
                std::mem::swap(&mut chosen[j], &mut v);
            }
            chosen.push(v);
        }
    }
    Some(chosen)
}

// Caller has already validated the request. No partial operation can be
// reported as success. Do not repeat a write after inconclusive readback.
pub(super) fn format(surface: &impl Surface, passages: &[Passage]) -> i32 {
    let mut initial = Vec::new();
    for part in passages {
        let mut previous = HashSet::new();
        for &span in part {
            let Some(face) = surface.read(span) else { return -5 };
            previous.insert(family(&face));
        }
        initial.push(previous);
    }
    let Some(options) = surface.options(passages[0][0]) else {
        return -6;
    };
    let Some(names) = palette(options, &initial) else {
        surface.close_menu();
        return -6;
    };
    let mut first = true;
    for (part, name) in passages.iter().zip(&names) {
        for &span in part {
            if surface.apply(span, name, first).is_none() {
                return -2;
            }
            first = false;
        }
    }
    for (part, name) in passages.iter().zip(&names) {
        for &span in part {
            if surface.read(span).is_none_or(|got| family(&got) != family(name)) {
                return -2;
            }
        }
    }
    passages.len() as i32
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::{Cell, RefCell};
    use std::collections::HashMap;
    fn items(s: &str) -> Vec<Vec<&str>> {
        ranges(s, "items", None)
            .unwrap()
            .iter()
            .map(|part| part.iter().map(|&(l, r)| &s[l..r]).collect())
            .collect()
    }

    #[test]
    fn groups_are_structural_and_keep_multi_line_entries_together() {
        assert_eq!(
            items("Intro:\r\n1. Setup?\r\nAnswer. 😀\r\n2. Setup?\r\nAnswer. 😀\r\n\r\nClosing"),
            [vec!["1. Setup?", "Answer. 😀"], vec!["2. Setup?", "Answer. 😀"]]
        );
        assert_eq!(
            items("• Plan\n  detail\n• Review\n  detail"),
            [vec!["• Plan", "detail"], vec!["• Review", "detail"]]
        );
        assert_eq!(items("Q?\nA\nQ?\nA"), [vec!["Q?", "A"], vec!["Q?", "A"]]);
        assert_eq!(items("Q? 😀\nA\nQ? 😀\nA"), [vec!["Q? 😀", "A"], vec!["Q? 😀", "A"]]);
        assert_eq!(
            items("First. More.\nAnother. More."),
            [vec!["First. More."], vec!["Another. More."]]
        );
        assert_eq!(
            items("First\npart\n\nSecond\npart\n-- \nSignature"),
            [vec!["First", "part"], vec!["Second", "part"]]
        );
        assert_eq!(
            items("Highlights:\nred\ngreen\nblue"),
            [vec!["red"], vec!["green"], vec!["blue"]]
        );
        assert!(ranges("One. Two.", "items", None).is_none());
        assert!(ranges("1. a\n3. b", "items", None).is_none());
        assert!(ranges("a\nb", "lines", Some(3)).is_none());
        assert_eq!(ranges("a\nb\n\nc", "paragraphs", None).unwrap().len(), 2);
        assert_eq!(ranges("Dr. A. Same. Same.", "sentences", Some(3)).unwrap().len(), 3);
    }
    #[test]
    fn periodic_style_reads_before_input_and_preserves_other_entries() {
        let groups = vec![vec![(0,1),(1,2)],vec![(2,3)],vec![(3,4)],vec![(4,5)]];
        let values = std::cell::RefCell::new([false, true, false, false, false]);
        let writes = std::cell::RefCell::new(Vec::new());
        let read = |(i,_): Span| Some(values.borrow()[i]);
        let write = |(i,_): Span| { writes.borrow_mut().push(i); values.borrow_mut()[i]=true; Some(()) };
        assert_eq!(style_pattern(&groups, 1, 2, |s| if s.0==4 {None} else {read(s)}, write), -5);
        assert!(writes.borrow().is_empty());
        assert_eq!(style_pattern(&groups, 1, 2, read, write), 4);
        assert_eq!(*writes.borrow(), vec![0,3]);
        assert_eq!(*values.borrow(), [true,true,false,true,false]);
        assert_eq!(style_pattern(&groups, 2, 2, read, |_| None), -2);
        assert_eq!(style_pattern(&groups, 2, 0, read, write), -5);
    }

    #[derive(Default)]
    struct Editor {
        labels: Vec<String>,
        writes: RefCell<HashMap<Span, String>>,
        changed: Cell<bool>,
        drift: bool,
        stale: bool,
    }
    impl Surface for Editor {
        fn read(&self, s: Span) -> Option<String> {
            if self.changed.get() {
                return None;
            }
            if self.drift && self.writes.borrow().len() >= 3 {
                return Some("Arial".into());
            }
            Some(self.writes.borrow().get(&s).cloned().unwrap_or("Arial".into()))
        }
        fn options(&self, _: Span) -> Option<Vec<String>> {
            Some(self.labels.clone())
        }
        fn apply(&self, s: Span, name: &str, _: bool) -> Option<()> {
            if self.changed.get() {
                return None;
            }
            self.writes.borrow_mut().insert(s, name.into());
            self.changed.set(self.stale);
            Some(())
        }
        fn close_menu(&self) {}
    }
    #[test]
    fn relies_on_actual_menu_and_independent_full_readback() {
        let p = ranges("One\nother\n\nOne\n\nOne", "items", Some(3)).unwrap();
        let editor = |labels: &[&str]| Editor {
            labels: labels.iter().map(|x| x.to_string()).collect(),
            ..Editor::default()
        };
        let short = editor(&["Sans Serif", "Arial", "Verdana"]);
        assert_eq!(format(&short, &p), -6);
        assert!(short.writes.borrow().is_empty());
        let fonts = ["Arial", "Georgia", "Verdana", "Tahoma"];
        let good = editor(&fonts);
        assert_eq!(format(&good, &p), 3);
        assert_eq!(good.writes.borrow().len(), 4);
        assert_eq!(good.writes.borrow()[&p[0][0]], good.writes.borrow()[&p[0][1]]);
        assert_eq!(good.writes.borrow().values().collect::<HashSet<_>>().len(), 3);
        assert!(!good.writes.borrow().values().any(|v| v == "Arial"));
        let mut stale = editor(&fonts);
        stale.stale = true;
        assert_eq!(format(&stale, &p), -2);
        assert_eq!(stale.writes.borrow().len(), 1);
        let mut drift = editor(&fonts);
        drift.drift = true;
        assert_eq!(format(&drift, &p), -2);
        assert_eq!(family("'Georgia', serif"), family("Georgia"));
    }
}
