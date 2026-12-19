use super::*;

#[test]
fn ascii_matches_generated_tables_without_changing_mixed_text() {
    for cp in 0u32..128 {
        let c = char::from_u32(cp).unwrap();
        let word = WORD_RANGES.iter().any(|&(a, b)| a <= cp && cp <= b);
        assert_eq!(MemoryTerms::word(c), word);
        let text = c.to_string();
        let expected = CASE_FOLDS
            .iter()
            .find(|pair| pair.0 == cp)
            .map_or(text.as_str(), |pair| pair.1);
        assert_eq!(MemoryTerms::fold(&text), expected);
    }
    assert_eq!(MemoryTerms::fold("A한ßİΣ_9-Z"), "a한ssi\u{307}σ_9-z");
    assert!(!MemoryTerms::word('-'));
    assert!(!MemoryTerms::word('\u{301}'));
}

#[test]
fn only_two_parents_and_the_stem_contribute_separate_words() {
    let (words, paths, modules) = MemoryTerms::terms("lead distant/alpha/./beta/Retry_queue.rs 끝");
    assert!(paths.contains("distant/alpha/./beta/retry_queue.rs"));
    assert!(modules.contains("retry_queue"));
    assert_eq!(
        words.into_iter().collect::<Vec<_>>(),
        ["alpha", "beta", "lead", "queue", "retry"]
    );
    assert_eq!(
        MemoryTerms::score(
            "distant leadalpha 끝",
            &MemoryTerms::terms("lead distant/alpha/beta/Retry_queue.rs 끝")
        ),
        0
    );
}

#[test]
fn module_bonus_is_symmetric_and_counted_once_per_identifier() {
    for (body, query, expected) in [
        ("RetryQueue", "RetryQueue", 9),
        ("retryqueue", "RetryQueue", 9),
        ("RetryQueue", "retryqueue", 9),
        ("RetryQueue", "retry", 0),
        ("retry_queue", "retry_queue", 10),
        ("RetryQueue retry_queue", "RetryQueue retry_queue", 19),
    ] {
        assert_eq!(
            MemoryTerms::score(body, &MemoryTerms::terms(query)),
            expected
        );
    }
}

#[test]
fn path_stems_preserve_the_builder_leading_dot_suffix_profile() {
    let (_, _, modules) = MemoryTerms::terms("src/.hidden src/..x src/...x src/.a.b");
    for name in [
        ".hidden",
        ".a",
        if MEMORY_LEADING_DOT_SUFFIX {
            "."
        } else {
            "..x"
        },
        if MEMORY_LEADING_DOT_SUFFIX {
            ".."
        } else {
            "...x"
        },
    ] {
        assert!(modules.contains(name), "missing {name}: {modules:?}");
    }
}

#[test]
fn normalization_preserves_lowercase_rather_than_casefold_and_punctuation_order() {
    for (text, expected) in [
        ("Straße STRASSE", "straße strasse"),
        ("İ I i", "i i i"),
        ("A-B A B foo_bar", "ab a b foo_bar"),
        ("  한글! 본문? ", "한글 본문"),
        ("e\u{301} É", "e é"),
        ("!@#$%^&*", ""),
        ("Ⅰ²０", "ⅰ²０"),
    ] {
        assert_eq!(MemoryTerms::normalize(text), expected);
    }
}

#[test]
fn normalization_observes_final_sigma_before_punctuation_and_combining_mark_removal() {
    for (text, expected) in [
        ("ΟΣ", "ος"),
        ("ΟΣΑ", "οσα"),
        ("🚀İΣ", "iς"),
        ("한Σ", "한σ"),
        ("ΟΣΣ", "οσς"),
        ("İΣ\u{301}İ", "iσi"),
        ("🧩 \u{301}!", ""),
        ("Σ", "σ"),
        ("AΣ\u{301}", "aς"),
        ("AΣ\u{301}B", "aσb"),
        ("AΣ'", "aς"),
        ("AΣ'B", "aσb"),
        ("AΣ B", "aς b"),
        ("AΣ\u{200d}B", "aσb"),
        ("AᵃΣ", "aᵃς"),
        ("ᵃΣ", "ᵃσ"),
    ] {
        assert_eq!(MemoryTerms::normalize(text), expected, "{text}");
    }
}

#[test]
fn normalization_uses_python_control_and_unicode_whitespace() {
    assert_eq!(
        MemoryTerms::normalize(" \tA\u{1c}B\u{1d}C\u{1e}D\u{1f}E\u{85}F\u{a0}G\u{2028}H\u{3000} "),
        "a b c d e f g h"
    );
    assert_eq!(MemoryTerms::normalize("A\u{200b}B\0C"), "abc");
    assert_eq!(MemoryTerms::normalize("A !\t- B"), "a b");
}

#[test]
fn path_scanner_matches_python_alternation_and_keeps_unmatched_text() {
    for (text, paths, remaining) in [
        (
            "a.b.c.d .env foo..bar.py alpha.한글.ts",
            vec!["a.b", "bar.py", "c.d", "한글.ts"],
            " .  .env foo..  alpha. ",
        ),
        (
            "src/foo.bar.py /x/y-z ./dir/a.rs. foo//bar.py",
            vec!["bar.py", "dir/a.rs", "src/foo.bar.py", "x/y-z"],
            "  /    foo// ",
        ),
        (
            "가.한.abc x.y-z.py foo.123β.JSON",
            vec!["-z.py", "foo.123", "x.y", "β.json", "한.abc"],
            "가.       ",
        ),
    ] {
        let (actual, rest) = MemoryTerms::extract_paths(text);
        assert_eq!(actual.into_iter().collect::<Vec<_>>(), paths);
        assert_eq!(rest, remaining);
    }
    let plain = "한".repeat(32768);
    assert_eq!(MemoryTerms::extract_paths(&plain), (BTreeSet::new(), plain));
}
