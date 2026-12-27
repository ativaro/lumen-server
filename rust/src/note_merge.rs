//! Two changes of one text brought together: line by line, inside a line word by word. Nothing is lost and nothing
//! stands twice: different places both hold, the same change holds once, different text put at the same place follows
//! one after the other, the same words changed give both lines, and a change wins over a deletion.
use std::borrow::Cow;
use std::collections::HashSet;
use std::ops::Range;

/// The work one merge may take, in compared items, all its places together. Past it there is no result (the caller's
/// old no), so no text costs more than this; a bound hit anywhere uses all of it up.
const STEPS: usize = 8_000_000;
/// A word looked up while lines are paired costs about three compared items.
const LOOKUP: usize = 3;
/// The most items one comparison may differ in; its memory grows with the square of it.
const DISTANCE: usize = 2_000;
/// Most pairs of lines of one changed place that are compared, and most words looked up doing so.
const PAIRS: usize = 10_000;
const LOOKUPS: usize = 500_000;
/// The longest title and text a note may have.
const TITLE: usize = 200;
const BODY: usize = 200_000;

type Hunks = Vec<(Range<usize>, Range<usize>)>;
type Clash<'c, 'a> =
    dyn FnMut(&[&'a str], Vec<&'a str>, Vec<&'a str>, &mut usize) -> Option<Vec<Cow<'a, str>>> + 'c;

/// Where `to` differs from `from`, as (range in `from`, range in `to`), in order (Myers).
fn diff(from: &[&str], to: &[&str], steps: &mut usize) -> Option<Hunks> {
    let start = from.iter().zip(to).take_while(|(a, b)| a == b).count();
    let end = from[start..]
        .iter()
        .rev()
        .zip(to[start..].iter().rev())
        .take_while(|(a, b)| a == b)
        .count();
    let (a, b) = (&from[start..from.len() - end], &to[start..to.len() - end]);
    if a.is_empty() || b.is_empty() {
        return Some(if a.is_empty() && b.is_empty() {
            vec![]
        } else {
            vec![(start..start + a.len(), start..start + b.len())]
        });
    }
    let max = (a.len() + b.len()).min(DISTANCE) as isize;
    let offset = max + 1;
    // `reach[k]`: how far in `a` the best path on diagonal k (x - y) has come.
    let mut reach = vec![0usize; 2 * max as usize + 3];
    let mut trace: Vec<Vec<usize>> = Vec::new();
    for d in 0..=max {
        for k in (-d..=d).step_by(2) {
            let at = (k + offset) as usize;
            let mut x = if k == -d || (k != d && reach[at - 1] < reach[at + 1]) {
                reach[at + 1]
            } else {
                reach[at - 1] + 1
            };
            let mut y = (x as isize - k) as usize;
            let came = x;
            while x < a.len() && y < b.len() && a[x] == b[y] {
                x += 1;
                y += 1;
            }
            let Some(left) = steps.checked_sub(1 + x - came) else {
                *steps = 0;
                return None;
            };
            *steps = left;
            reach[at] = x;
            if x >= a.len() && y >= b.len() {
                return Some(walk_back(&trace, a.len(), b.len(), start));
            }
        }
        trace.push(reach[(offset - d) as usize..=(offset + d) as usize].to_vec());
    }
    *steps = 0;
    None
}

/// The path found, from its end to its start, as hunks. `trace[d]` holds the reach of the diagonals -d..=d.
fn walk_back(trace: &[Vec<usize>], n: usize, m: usize, start: usize) -> Hunks {
    let (mut x, mut y) = (n, m);
    let mut hunks: Hunks = Vec::new();
    for d in (1..=trace.len() as isize).rev() {
        let row = &trace[d as usize - 1];
        let reach = |k: isize| row[(k + d - 1) as usize];
        let k = x as isize - y as isize;
        let down = k == -d || (k != d && reach(k - 1) < reach(k + 1));
        let before = if down { k + 1 } else { k - 1 };
        let px = reach(before);
        let py = (px as isize - before) as usize;
        let (a, b) = if down {
            (px..px, py..py + 1)
        } else {
            (px..px + 1, py..py)
        };
        let (a, b) = (
            a.start + start..a.end + start,
            b.start + start..b.end + start,
        );
        match hunks.last_mut() {
            Some((next_a, next_b)) if next_a.start == a.end && next_b.start == b.end => {
                next_a.start = a.start;
                next_b.start = b.start;
            }
            _ => hunks.push((a, b)),
        }
        (x, y) = (px, py);
    }
    hunks.reverse();
    hunks
}

/// One side's change of one place of the common text.
struct Change<'a> {
    old: Range<usize>,
    new: &'a [&'a str],
}

/// The words of every line of a hunk, old and new; `None` past the bound for pairing it line by line.
fn sets<'a>(old: &[&'a str], new: &[&'a str]) -> Option<[Vec<HashSet<&'a str>>; 2]> {
    // every line against every line; past this bound a hunk stays whole.
    if old.len() * new.len() > PAIRS {
        return None;
    }
    let content = |line: &&'a str| -> HashSet<&'a str> {
        words(line)
            .into_iter()
            .filter(|word| word.starts_with(char::is_alphanumeric))
            .collect()
    };
    let a: Vec<_> = old.iter().map(content).collect();
    (a.iter().map(HashSet::len).sum::<usize>() * new.len() <= LOOKUPS)
        .then(|| [a, new.iter().map(content).collect()])
}

/// Which line of `new` each line of `old` became: the pairs sharing most words, in order. A pair shares at least half
/// the words of its shorter line. None where lines were joined or split, or too many would have to be compared.
fn pairs(old: &[&str], new: &[&str], steps: &mut usize) -> Option<Vec<(usize, usize)>> {
    let [a, b] = sets(old, new)?;
    let lookups = a.iter().map(HashSet::len).sum::<usize>() * new.len();
    *steps = steps.saturating_sub(LOOKUP * lookups);
    if *steps == 0 {
        return None;
    }
    // One line holding all words of two neighbours: joined or split, and that is merged word by word across lines.
    let joined = |one: &[HashSet<&str>], two: &[HashSet<&str>]| {
        two.windows(2).any(|two| {
            !two[0].is_empty()
                && !two[1].is_empty()
                && one
                    .iter()
                    .any(|one| two[0].is_subset(one) && two[1].is_subset(one))
        })
    };
    if joined(&a, &b) || joined(&b, &a) {
        return None;
    }
    let score: Vec<Vec<usize>> = a
        .iter()
        .map(|x| {
            b.iter()
                .map(|y| {
                    let shared = x.intersection(y).count();
                    if 2 * shared >= x.len().min(y.len()) {
                        shared
                    } else {
                        0
                    }
                })
                .collect()
        })
        .collect();
    let mut best = vec![vec![0; new.len() + 1]; old.len() + 1];
    for i in (0..old.len()).rev() {
        for j in (0..new.len()).rev() {
            let paired = if score[i][j] > 0 {
                best[i + 1][j + 1] + score[i][j]
            } else {
                0
            };
            best[i][j] = paired.max(best[i + 1][j]).max(best[i][j + 1]);
        }
    }
    let (mut i, mut j, mut result) = (0, 0, Vec::new());
    while i < old.len() && j < new.len() {
        if score[i][j] > 0 && best[i][j] == best[i + 1][j + 1] + score[i][j] {
            result.push((i, j));
            (i, j) = (i + 1, j + 1);
        } else if best[i][j] == best[i + 1][j] {
            i += 1;
        } else {
            j += 1;
        }
    }
    Some(result)
}

/// The changes of one side. Of lines, a change of several counts line by line where the lines can be told apart: paired
/// by their words, else one for one where there are as many as before. A deletion always does: the other side may have
/// changed one of them only. Not of words: the blank or line end beside a changed word would be deleted without it.
fn changes<'a>(
    base: &[&str],
    side: &'a [&'a str],
    lines: bool,
    steps: &mut usize,
) -> Option<Vec<Change<'a>>> {
    let mut result = Vec::new();
    for (old, new) in diff(base, side, steps)? {
        let mut push = |old: Range<usize>, new: Range<usize>| {
            result.push(Change {
                old,
                new: &side[new],
            });
        };
        if !lines {
            push(old, new);
            continue;
        }
        let paired = pairs(&base[old.clone()], &side[new.clone()], steps).unwrap_or_default();
        if !paired.is_empty() {
            // Lines between two pairs were deleted or added.
            let (mut at, mut from) = (old.start, new.start);
            for (i, j) in paired
                .iter()
                .map(|(i, j)| (old.start + i, new.start + j))
                .chain([(old.end, new.end)])
            {
                if from < j {
                    push(at..at, from..j);
                }
                (at..i).for_each(|line| push(line..line + 1, j..j));
                if i < old.end {
                    push(i..i + 1, j..j + 1);
                }
                (at, from) = (i + 1, j + 1);
            }
        } else if new.is_empty() || new.len() == old.len() {
            let width = new.len() / old.len().max(1);
            for (index, at) in old.clone().enumerate() {
                let from = new.start + index * width;
                push(at..at + 1, from..from + width);
            }
        } else {
            push(old, new);
        }
    }
    Some(result)
}

/// Whether two changes touch the same place: overlapping ranges, an insertion inside a replaced range, or two
/// insertions at one point. Changes that only meet end to end do not.
fn touch(a: &Range<usize>, b: &Range<usize>) -> bool {
    a.start < b.end && b.start < a.end || a.is_empty() && b.is_empty() && a.start == b.start
}

fn takes_line(base: &[&str], change: &Change) -> bool {
    let ends = |items: &[&str]| items.iter().filter(|item| **item == "\n").count();
    ends(&base[change.old.clone()]) > ends(change.new)
}

/// Whether `side` typed inside a line whose beginning `other` rewrote and whose line end it took away: put together,
/// the typed words would slide onto the line above.
fn slid(base: &[&str], side: &[Change], other: &[Change]) -> bool {
    side.iter().filter(|c| c.old.is_empty()).any(|typed| {
        let at = typed.old.start;
        base[..at]
            .iter()
            .rposition(|item| *item == "\n")
            .is_some_and(|end| {
                other
                    .iter()
                    .any(|c| c.old.contains(&end) && takes_line(base, c))
                    && other
                        .iter()
                        .any(|c| c.old.start < at && c.old.end > end + 1)
            })
    })
}

/// Whether a change of words belongs to the place `range` it only meets: without that, the words of one side would
/// slide in front of what the other wrote as the start of a line (a new line, `- `, `## `). `written`: the place holds
/// a new line end, `before`: what stands last in front of the seam.
fn slides(
    base: &[&str],
    range: &Range<usize>,
    written: bool,
    before: &str,
    change: &Change,
) -> bool {
    let line_start = || change.old.start == 0 || base[change.old.start - 1] == "\n";
    change.old.start == range.end
        && before != "\n"
        && match change.new.first() {
            // A line end only taken away: what follows it would slide up.
            None => {
                (written || takes_line(base, change))
                    && base.get(change.old.end).is_some_and(|next| *next != "\n")
            }
            Some(&"\n") => false,
            Some(&first) => {
                written
                    || change.new.contains(&"\n")
                    || matches!(first, "-" | "*" | "+" | "#" | ">" | "|") && line_start()
            }
        }
}

/// `base[range]` with one side's changes in it.
fn applied<'a>(base: &[&'a str], range: Range<usize>, side: &[Change<'a>]) -> Vec<&'a str> {
    let mut result = Vec::new();
    let mut at = range.start;
    for change in side {
        result.extend_from_slice(&base[at..change.old.start]);
        result.extend_from_slice(change.new);
        at = change.old.end;
    }
    result.extend_from_slice(&base[at..range.end]);
    result
}

/// Both sides' changes of `base`. `clash` decides a place both changed differently (for two texts put at one place
/// its `base` is empty); `None` of it ends the merge. With `strict` any place both changed ends it.
fn three<'a>(
    base: &[&'a str],
    current: &'a [&'a str],
    new: &'a [&'a str],
    (by_line, strict): (bool, bool),
    steps: &mut usize,
    clash: &mut Clash<'_, 'a>,
) -> Option<Vec<Cow<'a, str>>> {
    let theirs = changes(base, current, by_line, steps)?;
    let ours = changes(base, new, by_line, steps)?;
    // Never true of lines: they hold no line end.
    if slid(base, &theirs, &ours) || slid(base, &ours, &theirs) {
        return None;
    }
    let (mut theirs, mut ours) = (theirs.into_iter().peekable(), ours.into_iter().peekable());
    let order = |c: &Change| (c.old.start, c.old.end);
    let borrowed = |items: Vec<&'a str>| items.into_iter().map(Cow::Borrowed);
    let mut result: Vec<Cow<str>> = Vec::new();
    let mut at = 0;
    loop {
        let first = match (theirs.peek(), ours.peek()) {
            (None, None) => break,
            (Some(a), Some(b)) => order(a) <= order(b),
            (a, _) => a.is_some(),
        };
        let change = if first { theirs.next()? } else { ours.next()? };
        let mut range = change.old.clone();
        let mut written = change.new.contains(&"\n");
        let mut before = match change.new.last() {
            Some(last) => last,
            None => range.start.checked_sub(1).map_or("\n", |at| base[at]),
        };
        let (mut a, mut b) = if first {
            (vec![change], vec![])
        } else {
            (vec![], vec![change])
        };
        loop {
            let joins = |c: &Change| {
                touch(&range, &c.old) || !by_line && slides(base, &range, written, before, c)
            };
            let (change, side) = if let Some(change) = theirs.next_if(joins) {
                (change, &mut a)
            } else if let Some(change) = ours.next_if(joins) {
                (change, &mut b)
            } else {
                break;
            };
            let end = change.old.end;
            written |= change.new.contains(&"\n");
            before = change.new.last().copied().unwrap_or(before);
            side.push(change);
            range.end = range.end.max(end);
        }
        result.extend(base[at..range.start].iter().copied().map(Cow::Borrowed));
        at = range.end;
        if b.is_empty() {
            result.extend(borrowed(applied(base, range, &a)));
        } else if a.is_empty() {
            result.extend(borrowed(applied(base, range, &b)));
        } else {
            if strict {
                return None;
            }
            let (a, b) = (
                applied(base, range.clone(), &a),
                applied(base, range.clone(), &b),
            );
            if a == b {
                result.extend(borrowed(a));
            } else {
                result.extend(clash(&base[range], a, b, steps)?);
            }
        }
    }
    result.extend(base[at..].iter().copied().map(Cow::Borrowed));
    Some(result)
}

/// A word, a run of blanks, a line end or one other character each.
fn words(text: &str) -> Vec<&str> {
    let kind = |c: char| match c {
        '\n' => 0,
        c if c.is_alphanumeric() => 1,
        c if c.is_whitespace() => 2,
        _ => 3,
    };
    let mut result = Vec::new();
    let mut start = 0;
    let mut last = None;
    for (at, c) in text.char_indices() {
        let next = kind(c);
        if last.is_some_and(|last| last != next || next == 0 || next == 3) {
            result.push(&text[start..at]);
            start = at;
        }
        last = Some(next);
    }
    if start < text.len() {
        result.push(&text[start..]);
    }
    result
}

/// Which of two changed texts already holds the other: it starts or ends with all its words. That is the same change
/// taken one step further (a line typed on after its first save, a change against a deletion).
fn holds(a: &[&str], b: &[&str]) -> Option<bool> {
    if b.starts_with(a) || b.ends_with(a) {
        Some(false)
    } else {
        (a.starts_with(b) || a.ends_with(b)).then_some(true)
    }
}

/// Words changed on both sides stay a clash unless one change holds the other (also a deletion). So does a result that
/// would glue two words: one side deleted the blank or line end between them, the other wrote beside it.
fn word_merge(base: &str, current: &str, new: &str, steps: &mut usize) -> Option<String> {
    let (base, current, new) = (words(base), words(current), words(new));
    let merged = three(
        &base,
        &current,
        &new,
        (false, false),
        steps,
        &mut |_, a, b, _| {
            let longer = if holds(&a, &b)? { a } else { b };
            Some(longer.into_iter().map(Cow::Borrowed).collect())
        },
    )?;
    let word = |text: &str| text.starts_with(char::is_alphanumeric);
    let glued = merged
        .windows(2)
        .any(|pair| word(&pair[0]) && word(&pair[1]));
    (!glued).then(|| merged.concat())
}

/// Lines both sides changed. Two texts put at one place follow one after the other, what stood there first first.
/// Changed lines are merged word by word; the same words changed give both lines; a side that only deleted them gives
/// way.
fn lines<'a>(
    base: &[&'a str],
    current: Vec<&'a str>,
    new: Vec<&'a str>,
    steps: &mut usize,
) -> Option<Vec<Cow<'a, str>>> {
    let both = |first: Vec<&'a str>, second: Vec<&'a str>| {
        first.into_iter().chain(second).map(Cow::Borrowed).collect()
    };
    if base.is_empty() {
        let (a, b) = (current.join("\n"), new.join("\n"));
        return Some(match holds(&words(&a), &words(&b)) {
            Some(true) => both(current, vec![]),
            Some(false) => both(new, vec![]),
            None => both(current, new),
        });
    }
    // Where both sides' lines are not merged word by word, what one side left as it was gives way to what the other
    // made of it: nothing stands twice, and what was deleted stays deleted.
    let typed = |side: &[&'a str], other: &[&str]| -> Vec<&'a str> {
        side.iter()
            .copied()
            .filter(|line| !base.contains(line) || other.contains(line))
            .collect()
    };
    let blank = |lines: &[&str]| lines.iter().all(|line| line.trim().is_empty());
    if blank(&current) && !blank(&new) {
        return Some(both(typed(&new, &current), vec![]));
    }
    if blank(&new) && !blank(&current) {
        return Some(both(typed(&current, &new), vec![]));
    }
    let (a, b) = (current.join("\n"), new.join("\n"));
    if let Some(text) = word_merge(&base.join("\n"), &a, &b, steps) {
        return Some(vec![Cow::Owned(text)]);
    }
    // Not merged because it was too much (of work, or a place too large to tell its lines apart): then no result,
    // never a whole section twice.
    let told_apart = [&current, &new]
        .iter()
        .all(|side| sets(base, side).is_some());
    (*steps > 0 && told_apart).then(|| both(typed(&current, &new), typed(&new, &current)))
}

/// `new` was written on `base`, and `current` is what stands now. With `strict` there is a result only where the places
/// `new` changed are untouched in `current`; a `new` that keeps none of two or more lines of `base` changed every
/// place. `None` also past the bound.
pub(crate) fn text(base: &str, current: &str, new: &str, strict: bool) -> Option<String> {
    if new == base || new == current {
        return Some(current.into());
    }
    if current == base {
        return Some(new.into());
    }
    // Line ends at the very end are no content: an editor adds or drops them, and that is no change of the last line.
    let ends = |text: &str| text.len() - text.trim_end_matches('\n').len();
    let tail = if ends(new) == ends(base) {
        ends(current)
    } else {
        ends(new)
    };
    let split = |text| {
        str::trim_end_matches(text, '\n')
            .split('\n')
            .collect::<Vec<&str>>()
    };
    let (base, current, new) = (split(base), split(current), split(new));
    let written = || base.iter().filter(|line| !line.trim().is_empty());
    if strict && written().count() > 1 && !written().any(|line| new.contains(line)) {
        return None;
    }
    let mut steps = STEPS;
    let merged = three(
        &base,
        &current,
        &new,
        (true, strict),
        &mut steps,
        &mut |base, a, b, steps| lines(base, a, b, steps),
    )?;
    Some(merged.join("\n") + &"\n".repeat(tail))
}

/// Title and text of a note that was changed twice, each as [title, text]. The tag header (`header` gives its length)
/// comes from the side that changed it. `None` is a no: both changed the header, or `strict` and a place changed on
/// both sides, or the result would be longer than a note may be, or past the bound.
pub(crate) fn note(
    base: [&str; 2],
    current: [&str; 2],
    new: [&str; 2],
    header: impl Fn(&str) -> usize,
    strict: bool,
) -> Option<[String; 2]> {
    let title = if new[0] == base[0] || new[0] == current[0] {
        current[0].into()
    } else if current[0] == base[0] {
        new[0].into()
    } else if strict {
        return None;
    } else {
        word_merge(base[0], current[0], new[0], &mut { STEPS })?
    };
    let split = |body: &str| {
        let (front, rest) = body.split_at(header(body));
        (front.to_owned(), rest.to_owned())
    };
    let (base_front, base_text) = split(base[1]);
    let (current_front, current_text) = split(current[1]);
    let (new_front, new_text) = split(new[1]);
    let front = if new_front == base_front || new_front == current_front {
        current_front
    } else if current_front == base_front {
        new_front
    } else {
        return None;
    };
    let body = front + &text(&base_text, &current_text, &new_text, strict)?;
    (!title.is_empty() && title.chars().count() <= TITLE && body.chars().count() <= BODY)
        .then_some([title, body])
}

#[cfg(test)]
mod tests {
    use super::*;

    fn merged(base: &str, current: &str, new: &str) -> String {
        text(base, current, new, false).expect("merges")
    }

    #[test]
    fn different_places_both_hold_and_the_same_change_holds_once() {
        let base = "a\nb\nc\nd";
        assert_eq!(merged(base, "A\nb\nc\nd", "a\nb\nc\nD"), "A\nb\nc\nD");
        assert_eq!(
            merged(base, "a\nX\nb\nc\nd", "a\nb\nc\nY\nd"),
            "a\nX\nb\nc\nY\nd"
        );
        assert_eq!(merged(base, "a\nB\nc\nd", "a\nB\nc\nd"), "a\nB\nc\nd");
        // Neighbouring lines, one changed by each.
        assert_eq!(merged(base, "a\nB\nc\nd", "a\nb\nC\nd"), "a\nB\nC\nd");
        // A line each inside one change of several lines.
        assert_eq!(merged(base, "a\nB\nC\nd", "a\nb\nc!\nd"), "a\nB\nC!\nd");
    }

    #[test]
    fn one_line_is_merged_word_by_word() {
        let base = "Brot und Butter holen";
        assert_eq!(
            merged(
                base,
                "Schwarzbrot und Butter holen",
                "Brot und Butter kaufen"
            ),
            "Schwarzbrot und Butter kaufen"
        );
        // The same words changed: both lines.
        assert_eq!(
            merged("Termin um 9", "Termin um 10", "Termin um 11"),
            "Termin um 10\nTermin um 11"
        );
        // Typing on after a save whose answer got lost doubles nothing.
        assert_eq!(merged("Milch", "Milch 2", "Milch 2 Liter"), "Milch 2 Liter");
        assert_eq!(
            merged("x\ny", "x\nMilch 2\ny", "x\nMilch 2 Liter\ny"),
            "x\nMilch 2 Liter\ny"
        );
        assert_eq!(merged("x", "x\nMilch", "x\nMilch\nBrot"), "x\nMilch\nBrot");
    }

    #[test]
    fn two_texts_at_one_place_follow_one_after_the_other() {
        assert_eq!(merged("x", "x\nMilch", "x\nBrot"), "x\nMilch\nBrot");
        assert_eq!(merged("x", "x\n- Milch", "x\n- Brot"), "x\n- Milch\n- Brot");
        // A word that only starts like the other is another word.
        assert_eq!(
            merged("x", "x\nMilch", "x\nMilchreis"),
            "x\nMilch\nMilchreis"
        );
        assert_eq!(merged("", "a", "b"), "a\nb");
    }

    #[test]
    fn a_change_wins_over_a_deletion() {
        assert_eq!(merged("a\nb\nc", "a\nc", "a\nB\nc"), "a\nB\nc");
        assert_eq!(merged("a\nb\nc", "a\nB\nc", "a\nc"), "a\nB\nc");
        assert_eq!(merged("a\nb\nc\nd", "d", "a\nb\nc!\nd"), "c!\nd");
        // A line put into deleted lines stays.
        assert_eq!(merged("a\nb\nc\nd", "a\nd", "a\nb\nneu\nc\nd"), "a\nneu\nd");
        assert_eq!(
            merged("eins zwei drei", "eins drei", "eins ZWEI drei"),
            "eins ZWEI drei"
        );
        // An editor that drops the last line end changes no line: what is put below stays a line of its own.
        assert_eq!(merged("a b\n", "a c", "a b\n- neu\n"), "a c\n- neu");
        assert_eq!(merged("a b", "a c", "a b\n## Neu\n"), "a c\n## Neu\n");
        // Lines joined beside a new line: the new line stays one, the joined one stands beside it.
        assert_eq!(merged("a b\nx", "a c x", "a b\n- neu\nx"), "a c x\n- neu");
        // A blank taken away beside a new word glues nothing together either.
        assert!(!merged("a .", "a.", "a b.").contains("ab"));
        // Nor does an empty line taken away put the other side's words in front of a list mark.
        assert_eq!(
            merged("\n- Brot", "- Milch", "Heute\n- Brot"),
            "Heute\n- Milch"
        );
        // Typed at the end of a line that the other side took away: that line stays, nothing slides up.
        assert_eq!(
            merged("- Milch\n- Brot", "- Milch 2", "- Milch\n- Brot 2"),
            "- Milch 2\n- Brot 2"
        );
        // A line deleted beside an edited one is that line deleted, not words of both mixed.
        assert_eq!(
            merged(
                "- Milch holen\n- Brot kaufen",
                "- Milch holen",
                "- Milch holen 2\n- Brot kaufen"
            ),
            "- Milch holen 2"
        );
        assert_eq!(
            merged(
                "- Milch holen\n- Brot kaufen",
                "- Milch holen 2",
                "- Milch holen\n- Brot kaufen 3"
            ),
            "- Milch holen 2\n- Brot kaufen 3"
        );
        // All of it deleted on one side while the other typed on one line: that line stays, the rest goes.
        assert_eq!(merged("a b\nc d", "", "a b\nc d e"), "c d e");
        // Lines joined on one side, a word changed on the other.
        assert_eq!(merged("a b\nc d", "a b c d", "a b\nC d"), "a b C d");
    }

    #[test]
    fn one_side_unchanged_gives_the_other_and_a_second_merge_adds_nothing() {
        let (base, a, b) = ("a\nb\nc", "a\nb\nc\nd", "0\na\nB\nc");
        assert_eq!(merged(base, base, a), a);
        assert_eq!(merged(base, a, base), a);
        let once = merged(base, a, b);
        assert_eq!(once, "0\na\nB\nc\nd");
        assert_eq!(merged(base, &once, b), once);
    }

    #[test]
    fn strict_takes_only_untouched_places() {
        let base = "a\nb\nc";
        assert_eq!(
            text(base, "A\nb\nc", "a\nb\nc\nd", true).as_deref(),
            Some("A\nb\nc\nd")
        );
        assert_eq!(text(base, "a\nb!\nc", "a\nB\nc", true), None);
        assert_eq!(text(base, "a\nc", "a\nB\nc", true), None);
        assert_eq!(text(base, "a\nb\nc\nx", "a\nb\nc\ny", true), None);
        assert_eq!(text("Brot holen", "Brot kaufen", "Milch holen", true), None);
        // A wholly new text is a change of every place, also of what was written below since.
        assert_eq!(text("a\nb", "a\nb\nlog", "Text", true), None);
        // One line is a line: changed, not rewritten.
        assert_eq!(text("a", "a\nlog", "A", true).as_deref(), Some("A\nlog"));
        assert_eq!(
            text("a\nb", "a\nb\nlog", "A\nb", true).as_deref(),
            Some("A\nb\nlog")
        );
    }

    #[test]
    fn title_and_tag_header() {
        let header = |body: &str| body.find("---\n\n").map_or(0, |at| at + 5);
        let base = ["Liste", "---\ntags: a\n---\n\nx"];
        let tagged = ["Liste", "---\ntags: b\n---\n\nx"];
        let typed = ["Einkaufsliste", "---\ntags: a\n---\n\nx\ny"];
        assert_eq!(
            note(base, tagged, typed, header, false),
            Some(["Einkaufsliste".into(), "---\ntags: b\n---\n\nx\ny".into()])
        );
        let other = ["Liste", "---\ntags: c\n---\n\nx"];
        assert_eq!(note(base, tagged, other, header, false), None);
        // The same words of the title changed twice.
        assert_eq!(
            note(base, ["Eins", base[1]], ["Zwei", base[1]], header, false),
            None
        );
        let long = "x".repeat(BODY);
        assert_eq!(
            note(["t", "x"], ["t", &long], ["t", "y"], header, false),
            None
        );
    }

    /// Every word both sides have stands in the result, whatever they did.
    #[test]
    fn nothing_typed_is_lost() {
        let mut seed = 7u64;
        let mut random = |n: u64| {
            seed = seed
                .wrapping_mul(6364136223846793005)
                .wrapping_add(1442695040888963407);
            (seed >> 33) % n
        };
        for round in 0..3000 {
            let base: Vec<String> = (0..random(8)).map(|n| format!("w{n} x y")).collect();
            let mut typed = Vec::new();
            let mut change = |tag: &str| {
                let mut side = base.clone();
                for n in 0..1 + random(4) {
                    let new = format!("{tag}{round}n{n}");
                    let at = random(side.len() as u64 + 1) as usize;
                    match random(3) {
                        0 if at < side.len() => side[at] = side[at].replace('x', &new),
                        1 if at < side.len() => {
                            side.remove(at);
                        }
                        _ => side.insert(at, new),
                    }
                }
                typed.extend(
                    side.iter()
                        .flat_map(|line| line.split(' '))
                        .filter(|word| word.starts_with(tag))
                        .map(str::to_owned),
                );
                side.join("\n")
            };
            let (a, b) = (change("a"), change("b"));
            let result = merged(&base.join("\n"), &a, &b);
            for word in &typed {
                let count = words(&result).iter().filter(|found| *found == word).count();
                assert!(count >= 1, "{word} lost: {base:?} {a:?} {b:?} {result:?}");
            }
        }
    }

    #[test]
    fn long_notes_merge_fast_and_hostile_ones_end() {
        let base: String = (0..5000)
            .map(|n| format!("Zeile {n} mit etwas Text darin\n"))
            .collect();
        let current = base.replace("Zeile 10 ", "Zeile zehn ");
        let new = base.replace("Zeile 4990 ", "Zeile zuletzt ");
        let started = std::time::Instant::now();
        assert!(merged(&base, &current, &new).contains("zehn"));
        eprintln!(
            "merge of {} characters: {:?}",
            base.len(),
            started.elapsed()
        );
        let one_line = "wort ".repeat(40000);
        let started = std::time::Instant::now();
        merged(&one_line, &format!("a {one_line}"), &format!("{one_line}b"));
        eprintln!(
            "merge of one line of {} characters: {:?}",
            one_line.len(),
            started.elapsed()
        );
        // Every line of a full note changed on both sides: pairing the lines stops at its bound.
        let lines: String = (0..99)
            .map(|n| (0..240).map(|w| format!("w{n}x{w} ")).collect::<String>() + "\n")
            .collect();
        let changed = |mark: &str| lines.replace('\n', &format!("{mark}\n")) + mark;
        let started = std::time::Instant::now();
        text(&lines, &changed("a"), &changed("b"), false);
        eprintln!(
            "merge of {} changed lines: {:?}",
            lines.matches('\n').count(),
            started.elapsed()
        );
        // Several such places, and several places too much for a word merge: the one budget ends both.
        let timed = |name: &str, base: &str, current: &str, new: &str| {
            let started = std::time::Instant::now();
            let result = text(base, current, new, false);
            eprintln!(
                "{name}: {} in {:?}",
                if result.is_some() { "merged" } else { "no" },
                started.elapsed()
            );
            result
        };
        let (mut many, mut theirs, mut ours) = (String::new(), String::new(), String::new());
        for b in 0..6 {
            for l in 0..99 {
                let line: String = (0..45).map(|w| format!("w{b}x{l}x{w} ")).collect();
                many += &format!("{line}\n");
                theirs += &format!("{line}x\n");
                ours += &format!("y {line}\n");
            }
            many += &format!("fest{b}\n");
            theirs += &format!("neu\nfest{b}\n");
            ours += &format!("auch\nfest{b}\n");
        }
        timed("many large places", &many, &theirs, &ours);
        let long = |tag: &str| {
            (0..20)
                .map(|l| {
                    (0..1500)
                        .map(|w| format!("{tag}{} ", (l * 7 + w) % 10))
                        .collect::<String>()
                        + "\n"
                })
                .collect::<String>()
        };
        // Too much to merge is a no, never both versions one after the other.
        assert_eq!(
            timed("rewritten lines", &long("a"), &long("b"), &long("c")),
            None
        );
        // One side alone rewrote a block too large to pair: that still merges with a change elsewhere, either way round.
        let block: String = (0..99)
            .map(|n| (0..300).map(|w| format!("v{n}x{w} ")).collect::<String>() + "\n")
            .collect();
        let whole = format!("Kopf\n{block}fest\nEnde");
        let rewritten = whole.replace("x1", "y1");
        let small = whole.replace("Ende", "Ende!");
        for (a, b) in [(&rewritten, &small), (&small, &rewritten)] {
            let result = timed("one side rewrote a block", &whole, a, b).expect("merges");
            assert!(result.contains("y1") && result.ends_with("Ende!"));
        }
        // Both changed such a block: never the block twice.
        let marked = |mark: &str| lines.replace('\n', &format!(" {mark}\n")) + mark;
        assert_eq!(
            timed(
                "both changed a large block",
                &lines,
                &marked("a"),
                &marked("b")
            ),
            None
        );
        // Nothing in common: past the bound, a no.
        let other: String = (0..200_000)
            .map(|n| if n % 2 == 0 { 'q' } else { '\n' })
            .collect();
        let started = std::time::Instant::now();
        let result = text(&base, &other, &new, false);
        eprintln!(
            "hostile: {} in {:?}",
            if result.is_some() { "merged" } else { "no" },
            started.elapsed()
        );
    }
}
