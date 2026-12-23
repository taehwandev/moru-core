use super::*;
fn parse(args: &[&str]) -> Option<OverheadCli> {
    OverheadCli::parse(
        Path::new("/core"),
        Path::new("/home/user"),
        &args.iter().map(OsString::from).collect::<Vec<_>>(),
    )
}
#[test]
fn defaults_and_repeated_values_keep_argument_contract() {
    let args = parse(&[]).unwrap();
    assert_eq!((args.days, args.min_turns, args.exit), (30, 1, None));
    assert_eq!(args.projects_dir, "/home/user/.claude/projects");
    assert_eq!(args.timings, "/home/user/.moru/timings.jsonl");
    assert_eq!(args.moru_root, "/core");
    let args = parse(&[
        "--days=2",
        "--d",
        "-3",
        "--alias-root",
        "a",
        "--alias",
        "b",
        "--exclude-session=skip",
        "--include-subagents",
        "--min-turns=-10",
        "--out=",
        "--md=x",
    ])
    .unwrap();
    assert_eq!((args.days, args.min_turns), (-3, -10));
    assert_eq!(args.alias_root, ["a", "b"]);
    assert_eq!(args.exclude_session, ["skip"]);
    assert_eq!(args.out, Some(String::new()));
    assert!(args.include_subagents);
}
#[test]
fn integer_coercion_preserves_python_unicode_and_separators() {
    for (text, expected) in [
        ("١_٢", 12),
        (" +００１ ", 1),
        ("\u{85}-2\u{85}", -2),
        ("-0", 0),
    ] {
        assert_eq!(OverheadCli::integer(text), Some(Ok(expected)));
    }
    for text in ["", "_1", "1_", "1__2", "+ 1", "1.0", "\u{1c}1", "²"] {
        assert_eq!(OverheadCli::integer(text), Some(Err(())), "{text:?}");
    }
    assert_eq!(
        OverheadCli::integer("9223372036854775808"),
        Some(Ok(i64::MAX))
    );
}
#[test]
fn ambiguous_names_and_negative_numbers_match_builder_profile() {
    assert_eq!(
        OverheadCli::name("--m"),
        Err("ambiguous option: --m could match --moru-root, --min-turns, --md".into())
    );
    assert!(!OverheadCli::option("-1\n"));
    assert!(!OverheadCli::option("-.5"));
    assert_eq!(
        OverheadCli::option("-1_0"),
        OverheadCli::NEGATIVE != "prefix"
    );
    assert!(!OverheadCli::option("-x y"));
    assert_eq!(
        OverheadCli::option("-1x"),
        OverheadCli::NEGATIVE != "prefix"
    );
}
#[test]
fn malformed_and_terminator_arguments_return_argparse_exit() {
    for args in [
        &["--"][..],
        &["--days"][..],
        &["--days", "x"][..],
        &["--include-subagents=x"][..],
    ] {
        assert_eq!(parse(args).unwrap().exit, Some(2));
    }
}
#[test]
fn help_layout_preserves_default_usage_and_alias_wrapping() {
    let help = OverheadCliHelp::help(78);
    assert!(help.starts_with("usage: moru_overhead_report.py [-h] [--days DAYS] [--since SINCE]\n                               [--until UNTIL] [--projects-dir PROJECTS_DIR]\n"));
    assert!(help.contains("  --alias-root ALIAS_ROOT\n                        another checkout path counted as moru-core, such as a\n                        pre-rename path\n"));
    assert!(help.ends_with("  --out OUT\n  --md MD\n"));
    assert!(OverheadCliHelp::help(18).contains("    such as a pre-\n    rename path\n"));
}

#[test]
fn wide_filter_bounds_do_not_relax_day_or_syntax_checks() {
    assert_eq!(
        parse(&["--min-turns=+９_223372036854775808"])
            .unwrap()
            .min_turns,
        i64::MAX
    );
    assert_eq!(
        parse(&["--min-turns=-9223372036854775809"])
            .unwrap()
            .min_turns,
        i64::MIN
    );
    assert_eq!(
        parse(&["--min-turns=9223372036854775808", "--min-turns=2"])
            .unwrap()
            .min_turns,
        2
    );
    assert!(parse(&["--days=9223372036854775808"]).is_none());
    assert_eq!(
        OverheadCli::integer("9223372036854775808__0"),
        Some(Err(()))
    );
}

#[test]
fn only_effective_day_offsets_need_calendar_arithmetic() {
    for days in ["--days=9223372036854775808", "--days=-9223372036854775809"] {
        let since = "--since=2026-10-01";
        assert_eq!(parse(&[days, since]).unwrap().exit, None);
        assert_eq!(parse(&[since, days]).unwrap().exit, None);
        assert_eq!(parse(&[days, "--days=1"]).unwrap().days, 1);
        assert!(parse(&[days, since, "--since="]).is_none());
        assert!(parse(&["--days=1", days]).is_none());
    }
}
