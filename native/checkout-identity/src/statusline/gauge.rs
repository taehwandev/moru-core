pub(crate) struct Gauge;

impl Gauge {
    const WIDTH: usize = 8;
    const PARTIAL: [char; 8] = [' ', '▏', '▎', '▍', '▌', '▋', '▊', '▉'];

    pub(super) fn append(out: &mut String, remaining: u32) {
        // 64/100 reduces to 16/25, so integer percentages cannot tie.
        let eighths = ((remaining.min(100) * 16 + 12) / 25) as usize;
        let full = eighths / 8;
        let rem = eighths % 8;
        out.reserve(Self::WIDTH * '█'.len_utf8());
        out.extend(std::iter::repeat_n('█', full));
        let mut used = full;
        if rem > 0 && full < Self::WIDTH {
            out.push(Self::PARTIAL[rem]);
            used += 1;
        }
        out.extend(std::iter::repeat_n('░', Self::WIDTH - used));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_integer_level_preserves_prefix_and_exact_eighths() {
        for remaining in 0..=100 {
            let mut out = String::from("5h ");
            Gauge::append(&mut out, remaining);
            let bar = out.strip_prefix("5h ").unwrap();
            assert_eq!(bar.chars().count(), 8);
            let units: usize = bar
                .chars()
                .map(|cell| match cell {
                    '█' => 8,
                    '░' => 0,
                    _ => Gauge::PARTIAL.iter().position(|&c| c == cell).unwrap(),
                })
                .sum();
            assert_eq!(
                units,
                (f64::from(remaining) / 100.0 * 64.0).round_ties_even() as usize
            );
        }
    }
}
