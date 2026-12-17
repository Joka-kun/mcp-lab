//! NFC/name keys compatible with the Python fixture's Unicode 15 data.
use std::{borrow::Cow, collections::HashMap, sync::LazyLock};

use unicode_normalization::UnicodeNormalization;

use crate::Failure;

#[derive(Default)]
struct UnicodeData {
    unassigned: Vec<(u32, u32)>,
    fold: HashMap<char, &'static str>,
    nonprintable: Vec<(u32, u32)>,
    alphanumeric: Vec<(u32, u32)>,
}

static DATA: LazyLock<UnicodeData> = LazyLock::new(|| {
    let mut data = UnicodeData::default();
    let number = |value| u32::from_str_radix(value, 16).expect("generated Unicode scalar");
    for line in include_str!("../project_unicode15.txt").lines().skip(1) {
        let entries = &line[1..];
        let ranges = match line.as_bytes()[0] {
            b'-' => &mut data.unassigned,
            b'!' => &mut data.nonprintable,
            b'+' => &mut data.alphanumeric,
            b'=' => {
                let (key, value) = entries.split_once(';').expect("generated casefold entry");
                data.fold.insert(
                    char::from_u32(number(key)).expect("Unicode character"),
                    value,
                );
                continue;
            }
            _ => unreachable!("generated Unicode table tag"),
        };
        for pair in entries.split(',') {
            let (start, end) = pair.split_once(';').expect("generated Unicode range");
            ranges.push((number(start), number(end)));
        }
    }
    data
});

fn python_whitespace(c: char) -> bool {
    c.is_whitespace() || ('\x1c'..='\x1f').contains(&c)
}

fn contains_range(ranges: &[(u32, u32)], c: char) -> bool {
    let cp = u32::from(c);
    let range = ranges.partition_point(|entry| entry.1 < cp);
    ranges.get(range).is_some_and(|entry| entry.0 <= cp)
}

pub(super) fn python_printable(c: char) -> bool {
    if c.is_ascii() {
        return !c.is_ascii_control();
    }
    !contains_range(&DATA.unassigned, c) && !contains_range(&DATA.nonprintable, c)
}

pub(super) fn python_word(c: char) -> bool {
    c == '_'
        || c.is_ascii_alphanumeric()
        || (!c.is_ascii() && contains_range(&DATA.alphanumeric, c))
}

const MAX_NAME_CHARS: usize = 80;
// Canonical decomposition of any scalar in the pinned Unicode table has
// at most four scalars (verified below). NFC preserves NFD length; each
// input scalar contributes at least one. Unassigned scalars are preserved.
const MAX_NAME_INPUT_CHARS: usize = MAX_NAME_CHARS * 4;

fn bounded_nfc(value: &str) -> Option<Cow<'_, str>> {
    // Limit the normalization iterator's internal combining-mark buffer,
    // not just its output. The byte fast path rejects huge invalid names.
    if value.len() > MAX_NAME_INPUT_CHARS * 4
        || (value.len() > MAX_NAME_INPUT_CHARS
            && value.chars().take(MAX_NAME_INPUT_CHARS + 1).count() > MAX_NAME_INPUT_CHARS)
    {
        return None;
    }
    if value.is_ascii() {
        return (value.len() <= MAX_NAME_CHARS).then_some(Cow::Borrowed(value));
    }
    let mut normalized = String::new();
    let mut remaining = MAX_NAME_CHARS;
    let mut append = |ch| {
        remaining = remaining.checked_sub(1)?;
        normalized.push(ch);
        Some(())
    };
    let mut start = 0;
    for (index, c) in value.char_indices() {
        if contains_range(&DATA.unassigned, c) {
            // UAX #15: preserve earlier unassigned scalars as combining-class
            // zero boundaries when using a newer normalization implementation.
            for ch in value[start..index].nfc() {
                append(ch)?;
            }
            append(c)?;
            start = index + c.len_utf8();
        }
    }
    for ch in value[start..].nfc() {
        append(ch)?;
    }
    Some(Cow::Owned(normalized))
}

pub(super) fn fold(value: &str) -> String {
    let mut folded = String::with_capacity(value.len());
    fold_into(value, &mut folded);
    folded
}

pub(super) fn fold_into(value: &str, folded: &mut String) {
    folded.clear();
    if value.is_ascii() {
        folded.push_str(value);
        folded.make_ascii_lowercase();
        return;
    }
    for c in value.chars() {
        if c.is_ascii() {
            folded.push(c.to_ascii_lowercase());
        } else if let Some(mapped) = DATA.fold.get(&c) {
            folded.push_str(mapped);
        } else {
            folded.push(c);
        }
    }
}

pub(super) fn query(value: &str) -> Result<String, Failure> {
    const MAX_QUERY_CHARS: usize = 160;
    // UTF-8 scalars occupy 1–4 bytes. Avoid scanning definitely short or
    // definitely oversized input; only the bounded middle needs counting.
    if value.len() > MAX_QUERY_CHARS * 4
        || (value.len() > MAX_QUERY_CHARS && value.chars().count() > MAX_QUERY_CHARS)
    {
        return Err("project query exceeds the fixture contract".into());
    }
    Ok(fold(value.trim_matches(python_whitespace)))
}

#[derive(Debug)]
pub(super) struct NameError(pub(super) &'static str);

impl std::fmt::Display for NameError {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        out.write_str(self.0)
    }
}

impl std::error::Error for NameError {}

pub(super) fn name(value: &str) -> Result<(String, String), NameError> {
    let normalized = bounded_nfc(value.trim_matches(python_whitespace))
        .ok_or(NameError("workspace name must contain 1-80 characters"))?;
    if normalized.is_empty() {
        return Err(NameError("workspace name must contain 1-80 characters"));
    }
    if normalized.chars().any(|c| c.is_ascii_control()) {
        return Err(NameError(
            "workspace name must not contain control characters",
        ));
    }
    let key = fold(&normalized);
    Ok((normalized.into_owned(), key))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn python_nfc_full_fold_and_space_are_distinct_steps() {
        assert_eq!(
            name("\x1c Cafe\u{301} STRAẞE \x1f").unwrap(),
            ("Café STRAẞE".into(), "café strasse".into())
        );
        assert_eq!(fold("ΟΣ Ꭰ ﬁ"), "οσ Ꭰ fi");
        // U+1AD0 was unassigned in the fixture's Unicode version.
        assert_eq!(name("A\u{1ad0}\u{301}").unwrap().0, "A\u{1ad0}\u{301}");
    }

    #[test]
    fn fold_lowercases_and_unicode_folds_but_keeps_whitespace() {
        assert_eq!(fold("Beta"), fold("beta"));
        assert_eq!(fold("ZETA \"Y\""), fold("zeta \"y\""));
        // fold lowercases and Unicode-folds but preserves whitespace.
        assert_eq!(fold("  A  "), "  a  ");
    }

    #[test]
    fn reusable_fold_buffer_preserves_casefold_and_clears_previous_content() {
        let mut scratch = String::new();
        for (value, expected) in [
            ("Longer ASCII NAME", "longer ascii name"),
            ("ſecret", "secret"),
            ("STRAẞE", "strasse"),
            ("ΟΣ Ꭰ ﬁ", "οσ Ꭰ fi"),
            ("A", "a"),
            ("", ""),
        ] {
            fold_into(value, &mut scratch);
            assert_eq!(scratch, expected);
            assert_eq!(fold(value), expected);
        }
        let capacity = scratch.capacity();
        for _ in 0..512 {
            fold_into("src", &mut scratch);
            assert_eq!(scratch, "src");
            assert_eq!(scratch.capacity(), capacity);
        }
    }

    #[test]
    fn query_preserves_unicode_length_and_pretrim_boundaries() {
        for scalar in ["A", "é", "界", "🙂"] {
            let at_limit = scalar.repeat(160);
            assert_eq!(query(&at_limit).unwrap(), fold(&at_limit));
            assert!(query(&scalar.repeat(161)).is_err());
        }
        let mixed = format!("{}{}", "A".repeat(80), "🙂".repeat(80));
        assert_eq!(query(&mixed).unwrap(), fold(&mixed));
        assert!(query(&format!("{mixed}a")).is_err());
        assert!(query(&format!("{}a", "🙂".repeat(160))).is_err());
        assert_eq!(query(&format!("{}a", " ".repeat(159))).unwrap(), "a");
        assert!(query(&format!("{}a", " ".repeat(160))).is_err());
        assert!(query(&"🙂".repeat(262_144)).is_err());
    }

    #[test]
    fn name_limits_apply_after_trim_and_normalization() {
        for scalar in ["a", "é", "界", "🙂", "e\u{301}"] {
            let at_limit = scalar.repeat(80);
            let accepted = name(&format!(" \u{2003}{at_limit}\x1f ")).unwrap();
            assert_eq!(accepted.0.chars().count(), 80);
            assert_eq!(accepted.1, fold(&accepted.0));
            assert_eq!(
                name(&scalar.repeat(81)).unwrap_err().0,
                "workspace name must contain 1-80 characters"
            );
        }
        assert_eq!(
            name(&"a".repeat(1_048_576)).unwrap_err().0,
            "workspace name must contain 1-80 characters"
        );
        assert_eq!(
            name("a\0b").unwrap_err().0,
            "workspace name must not contain control characters"
        );
        assert_eq!(
            name(&format!("\0{}", "a".repeat(80))).unwrap_err().0,
            "workspace name must contain 1-80 characters"
        );
    }

    #[test]
    fn canonical_decomposition_bound_covers_all_unicode_scalars() {
        let mut maximum = 0;
        for scalar in (0..=0x10ffff).filter_map(char::from_u32) {
            let mut count = 0;
            unicode_normalization::char::decompose_canonical(scalar, |_| count += 1);
            maximum = maximum.max(count);
            assert!((1..=4).contains(&count), "{scalar:?}");
        }
        assert_eq!(maximum, 4);
        // Four decomposed scalars can still compose into one valid name scalar.
        let greek = "\u{03b1}\u{0313}\u{0300}\u{0345}".repeat(80);
        assert_eq!(greek.chars().count(), MAX_NAME_INPUT_CHARS);
        assert_eq!(bounded_nfc(&greek).unwrap().chars().count(), MAX_NAME_CHARS);
        assert!(bounded_nfc(&format!("{greek}a")).is_none());
        assert!(bounded_nfc(&"\u{0301}".repeat(1_048_576)).is_none());
    }

    #[test]
    fn bounded_normalization_matches_unbounded_reference() {
        for scalar in [
            "a",
            "é",
            "界",
            "🙂",
            "e\u{301}",
            "A\u{1ad0}\u{301}",
            "\u{1100}\u{1161}\u{11a8}",
        ] {
            for count in [0, 1, 26, 27, 79, 80, 81, 4096] {
                let input = scalar.repeat(count);
                let mut reference = String::new();
                let mut start = 0;
                for (index, ch) in input.char_indices() {
                    if contains_range(&DATA.unassigned, ch) {
                        reference.extend(input[start..index].nfc());
                        reference.push(ch);
                        start = index + ch.len_utf8();
                    }
                }
                reference.extend(input[start..].nfc());
                let expected =
                    (reference.chars().count() <= MAX_NAME_CHARS).then_some(reference.as_str());
                assert_eq!(
                    bounded_nfc(&input).as_deref(),
                    expected,
                    "{scalar:?} x {count}"
                );
            }
        }
        // Reject large normalized output without retaining it.
        assert!(bounded_nfc(&"é".repeat(262_144)).is_none());
    }

    #[test]
    fn query_trims_and_lowercases() {
        assert_eq!(query("  BETA ").unwrap(), "beta");
        assert_eq!(query("").unwrap(), "");
    }
}
