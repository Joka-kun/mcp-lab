//! Text character classes shared by read projections that match Python.

/// Character predicate for Python's str.isspace() and Unicode str.strip().
pub(super) fn is_whitespace(c: char) -> bool {
    c.is_whitespace() || ('\x1c'..='\x1f').contains(&c)
}

/// Python's not value.strip() including the empty string.
pub(super) fn is_blank(value: &str) -> bool {
    value.chars().all(is_whitespace)
}

/// Character predicate for str.splitlines() boundaries. A caller splitting
/// directly on these characters must tolerate the empty segment from CRLF.
pub(super) fn is_line_break(c: char) -> bool {
    matches!(
        c,
        '\n'..='\r' | '\x1c'..='\x1e' | '\u{0085}' | '\u{2028}' | '\u{2029}'
    )
}

#[test]
fn whitespace_and_line_breaks_remain_distinct() {
    assert!(is_blank(""));
    assert!(is_blank("\u{85}\x1f"));
    assert!(!is_blank("\u{85}x"));
    for c in ['\n', '\x0b', '\r', '\x1c', '\x1e', '\u{85}', '\u{2028}'] {
        assert!(is_whitespace(c) && is_line_break(c), "{c:?}");
    }
    for c in [' ', '\t', '\x1f', '\u{a0}', '\u{2003}'] {
        assert!(is_whitespace(c) && !is_line_break(c), "{c:?}");
    }
    for c in ['x', '\0', '\u{200b}', '\u{feff}'] {
        assert!(!is_whitespace(c) && !is_line_break(c), "{c:?}");
    }
}

#[test]
fn unicode_text_matches_python_character_tables() {
    // Python 3.12 str.isspace()/splitlines() reference tables. Explicit
    // scalar ranges make this independent of Rust's Unicode predicates.
    for c in (0..=0x10ffff).filter_map(char::from_u32) {
        let cp = u32::from(c);
        let whitespace = matches!(
            cp,
            0x09..=0x0d | 0x1c..=0x20 | 0x85 | 0xa0 | 0x1680
                | 0x2000..=0x200a | 0x2028 | 0x2029 | 0x202f
                | 0x205f | 0x3000
        );
        let line_break = matches!(cp, 0x0a..=0x0d | 0x1c..=0x1e | 0x85 | 0x2028 | 0x2029);
        assert_eq!(is_whitespace(c), whitespace, "whitespace {c:?}");
        assert_eq!(is_line_break(c), line_break, "line break {c:?}");
    }
}
