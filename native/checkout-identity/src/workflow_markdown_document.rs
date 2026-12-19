//! owner: bounded Markdown document facts; allowed imports: standard text; forbidden imports: files and processes; callers/tests: envelope, strict card and validation probes; verification: header flags, heading boundaries and character limits

const HEADINGS: [&str; 7] = [
    "## Use When",
    "## Decision Rule",
    "## Common Rationalizations",
    "## Red Flags",
    "## Do Not",
    "## Stop If",
    "## Verification",
];

pub(in super::super) struct Document<'a> {
    text: &'a str,
    pub(in super::super) size: usize,
}

impl<'a> Document<'a> {
    pub(in super::super) fn new(text: &'a str, long: bool) -> Option<Self> {
        let limit = if long { 65_536 } else { 8192 };
        let size = text.chars().take(limit + 1).count();
        (size <= limit).then_some(Self { text, size })
    }

    pub(in super::super) fn frontmatter(&self) -> (u8, u8, bool) {
        let text = self.text;
        let Some(body) = text.strip_prefix("---\n") else {
            return (1, 0, false);
        };
        let Some((header, _)) = body.split_once("\n---") else {
            return (2, 0, false);
        };
        let mut missing = 0;
        for (i, key) in ["keyflow_id:", "status:", "type:"].iter().enumerate() {
            if !header.contains(*key) {
                missing |= 1 << i;
            }
        }
        (0, missing, header.contains("moru_card_contract: strict"))
    }

    pub(in super::super) fn missing_headings(&self) -> u8 {
        let text = self.text;
        let mut missing = (1 << HEADINGS.len()) - 1;
        for line in text.split('\n') {
            for (i, heading) in HEADINGS.iter().enumerate() {
                if line.strip_prefix(*heading).is_some_and(|suffix| {
                    suffix
                        .chars()
                        .next()
                        .is_none_or(|ch| ch.is_whitespace() || matches!(ch, '\x1c'..='\x1f'))
                }) {
                    missing &= !(1 << i);
                }
            }
        }
        missing
    }
}

#[test]
fn strict_document_uses_character_limits_and_exact_heading_boundaries() {
    let text = "---\nmoru_card_contract: strict\n---\n## VerificationExtra\n## Use When\u{a0}안내";
    let doc = Document::new(text, false).unwrap();
    assert_eq!(doc.frontmatter(), (0, 7, true));
    assert_eq!(doc.missing_headings(), 126);
    assert!(Document::new(&"한".repeat(8192), false).is_some());
    assert!(Document::new(&"한".repeat(8193), false).is_none());
}
