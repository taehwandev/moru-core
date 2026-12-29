//! owner: ArgparseHelp; allowed imports: std string and collection handling;
//! forbidden imports: I/O, environment and interpreter startup;
//! callers/tests: native CLI help and errors; verification: argparse parity.

use std::collections::VecDeque;

pub(crate) struct ArgparseHelp;

impl ArgparseHelp {
    pub(crate) fn usage(prog: &str, parts: &[&str], width: usize) -> String {
        Self::usage_with_positionals(prog, parts, &[], width)
    }

    // Keep the action boundary explicit: a required option's metavar can
    // look exactly like a positional in argparse's preformatted parts.
    pub(crate) fn usage_with_positionals(
        prog: &str,
        optionals: &[&str],
        positionals: &[&str],
        width: usize,
    ) -> String {
        const PREFIX: &str = "usage: ";
        let mut out = format!("{PREFIX}{prog}");
        let mut length = out.chars().count();
        let parts = optionals.iter().chain(positionals);
        let args_width = parts
            .clone()
            .map(|p| 1 + p.chars().count())
            .sum::<usize>()
            .saturating_sub(1);
        let wrap = length + 1 + args_width > width;
        let own_line = wrap && length * 4 > width * 3;
        let indent = if own_line { PREFIX.len() } else { length + 1 };

        // Python 3.9 HelpFormatter wraps the groups independently unless a
        // long program name leaves room for all arguments on the next line.
        let separate = wrap && !optionals.is_empty() && (!own_line || indent + args_width > width);
        for (index, part) in parts.enumerate() {
            let size = part.chars().count();
            if (own_line && index == 0)
                || (separate && index == optionals.len())
                || length + 1 + size > width
            {
                out.push('\n');
                out.push_str(&" ".repeat(indent));
                length = indent;
            } else {
                out.push(' ');
                length += 1;
            }
            out.push_str(part);
            length += size;
        }
        out.push('\n');
        out
    }
    pub(crate) fn help(
        prog: &str,
        parts: &[&str],
        description: &str,
        title: &str,
        rows: &[(&str, &str)],
        width: usize,
    ) -> String {
        let mut out = Self::usage(prog, parts, width);
        out.push('\n');
        out.push_str(&Self::wrap(description, width).join("\n"));
        out.push_str("\n\n");
        out.push_str(title);
        out.push('\n');
        let position = 24.min(width.saturating_sub(20).max(4));
        let help_width = width.saturating_sub(position).max(11);
        for &(name, help) in rows {
            out.push_str("  ");
            out.push_str(name);
            if help.is_empty() {
                out.push('\n');
                continue;
            }
            if name.len() > position.saturating_sub(4) {
                out.push('\n');
                out.push_str(&" ".repeat(position));
            } else {
                out.push_str(&" ".repeat(position - 2 - name.len()));
            }
            for (index, line) in Self::wrap(help, help_width).iter().enumerate() {
                if index > 0 {
                    out.push_str(&" ".repeat(position));
                }
                out.push_str(line);
                out.push('\n');
            }
        }
        out
    }
    pub(crate) fn epilog(text: &str, width: usize) -> String {
        Self::wrap(text, width).join("\n")
    }

    fn wrap(text: &str, width: usize) -> Vec<String> {
        let mut chunks = VecDeque::new();
        for (index, word) in text.split_whitespace().enumerate() {
            if index > 0 {
                chunks.push_back(" ".to_owned());
            }
            // Help descriptions are fixed ASCII. Match textwrap's word-internal hyphens.
            let mut start = 0;
            for (at, _) in word.match_indices('-') {
                if at >= 2 && word.len() - at - 1 >= 2 {
                    chunks.push_back(word[start..=at].to_owned());
                    start = at + 1;
                }
            }
            if start < word.len() {
                chunks.push_back(word[start..].to_owned());
            }
        }
        let mut lines = Vec::new();
        while !chunks.is_empty() {
            while chunks.front().is_some_and(|v| v == " ") {
                chunks.pop_front();
            }
            let mut line = String::new();
            while chunks
                .front()
                .is_some_and(|v| line.len() + v.len() <= width)
            {
                line.push_str(&chunks.pop_front().unwrap());
            }
            if chunks.front().is_some_and(|v| v.len() > width) {
                let take = width - line.len();
                if take > 0 {
                    let chunk = chunks.front_mut().unwrap();
                    line.push_str(&chunk[..take]);
                    chunk.drain(..take);
                }
            }
            while line.ends_with(' ') {
                line.pop();
            }
            if !line.is_empty() {
                lines.push(line);
            }
        }
        lines
    }
}

#[cfg(test)]
mod tests {
    use super::ArgparseHelp;

    // ArgumentParser.format_usage() on Python 3.9 reserves two terminal columns.
    #[test]
    fn wrapped_positionals_start_after_the_last_option_line() {
        let options = [
            "[-h]",
            "[--output OUTPUT]",
            "[--format FORMAT]",
            "[--target TARGET]",
            "[--count COUNT]",
            "[--level LEVEL]",
            "[--run RUN]",
        ];
        let first = "usage: tool [-h] [--output OUTPUT] [--format FORMAT]";
        let target = "[--target TARGET]";
        let rest = "[--count COUNT] [--level LEVEL]";
        let next = "\n            ";
        for (columns, expected) in [
            (60, format!("{first}{next}{target} [--count COUNT]{next}[--level LEVEL] [--run RUN]{next}input mode\n")),
            (80, format!("{first} {target}{next}{rest} [--run RUN]{next}input mode\n")),
            (110, format!("{first} {target} {rest}{next}[--run RUN]{next}input mode\n")),
            (200, format!("{first} {target} {rest} [--run RUN] input mode\n")),
        ] {
            assert_eq!(
                ArgparseHelp::usage_with_positionals("tool", &options, &["input", "mode"], columns - 2),
                expected,
                "COLUMNS={columns}"
            );
        }
    }

    #[test]
    fn long_program_rejoins_groups_only_when_the_arguments_fit() {
        let usage = |columns: usize| {
            ArgparseHelp::usage_with_positionals(
                "tool-with-a-long-name",
                &["[-h]", "[--out OUT]"],
                &["input", "[mode]"],
                columns - 2,
            )
        };
        assert_eq!(
            usage(37),
            "usage: tool-with-a-long-name\n       [-h] [--out OUT]\n       input [mode]\n"
        );
        assert_eq!(
            usage(38),
            "usage: tool-with-a-long-name\n       [-h] [--out OUT] input [mode]\n"
        );
        // At 40 columns the program fits the 75% rule again.
        let indent = "\n                             ";
        assert_eq!(
            usage(40),
            format!(
                "usage: tool-with-a-long-name [-h]{indent}[--out OUT]{indent}input{indent}[mode]\n"
            )
        );
    }

    #[test]
    fn positionals_alone_can_follow_the_program() {
        assert_eq!(
            ArgparseHelp::usage_with_positionals("tool", &[], &["first", "second", "third"], 24),
            "usage: tool first second\n            third\n"
        );
        assert_eq!(ArgparseHelp::usage("tool", &[], 24), "usage: tool\n");
    }
}
