//! owner: prepared setup decisions; allowed imports: none in production;
//! forbidden imports: filesystem, provider configuration, launchctl and dispatch;
//! callers/tests: Core profile and maintenance scheduler decision fixtures;
//! verification: fixture tables for marker, profile and scheduler decisions.

pub(super) struct SetupVerification;

impl SetupVerification {
    pub(super) fn marker_decision(
        begin_count: usize,
        end_count: usize,
        reversed_order: bool,
    ) -> &'static str {
        match (begin_count, end_count, reversed_order) {
            (0, 0, _) => "absent",
            (1, 1, false) => "replace",
            (1, 1, true) => "invalid_order",
            _ => "invalid_markers",
        }
    }

    pub(super) fn profile_diff(matches: bool, clear: bool) -> &'static str {
        match (matches, clear) {
            (true, _) => "keep",
            (false, true) => "clear",
            (false, false) => "set",
        }
    }

    pub(super) fn scheduler_health(
        matches: bool,
        loaded: bool,
        isolated_home: bool,
    ) -> &'static str {
        match (matches, loaded, isolated_home) {
            (_, _, true) => "skipped_isolated_home",
            (true, true, false) => "ok",
            _ => "missing",
        }
    }
}

#[cfg(test)]
mod tests {
    use super::SetupVerification;

    #[test]
    fn marker_fixtures() {
        for (begin, end, reversed, expected) in [
            (0, 0, false, "absent"),
            (0, 1, true, "invalid_markers"),
            (1, 0, true, "invalid_markers"),
            (2, 1, false, "invalid_markers"),
            (1, 2, true, "invalid_markers"),
            (1, 1, true, "invalid_order"),
            (1, 1, false, "replace"),
        ] {
            assert_eq!(
                SetupVerification::marker_decision(begin, end, reversed),
                expected
            );
        }
    }

    #[test]
    fn profile_fixtures() {
        for (matches, clear, expected) in [
            (true, true, "keep"),
            (true, false, "keep"),
            (false, true, "clear"),
            (false, false, "set"),
        ] {
            assert_eq!(SetupVerification::profile_diff(matches, clear), expected);
        }
    }

    #[test]
    fn scheduler_fixtures() {
        for (matches, loaded, expected) in [
            (true, true, "ok"),
            (false, true, "missing"),
            (true, false, "missing"),
            (false, false, "missing"),
        ] {
            assert_eq!(
                SetupVerification::scheduler_health(matches, loaded, false),
                expected
            );
            assert_eq!(
                SetupVerification::scheduler_health(matches, loaded, true),
                "skipped_isolated_home"
            );
        }
    }
}
