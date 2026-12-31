//! The lookup is exact and reciprocal. A counter or a truncated name needs corroboration.
use super::parts::Delivery;
use crate::api::ApiError;
use std::collections::{BTreeMap, HashMap, HashSet};
use unicode_normalization::UnicodeNormalization;

#[derive(Default)]
pub(super) struct Group {
    pub media: Vec<i32>,
    pub notes: Vec<i32>,
    pub albums: BTreeMap<i32, String>,
    /// Notes that disagree about one picture: none of them is followed, all of them belong to it.
    pub unclear: Vec<i32>,
    pub ambiguous: bool,
}
type Index = HashMap<String, Vec<i32>>;
fn split(path: &str) -> (&str, &str) {
    path.rsplit_once('/').unwrap_or(("", path))
}
/// `A.jpg(1)` and `A.jpg.supplemental-metadata(1)` carry the number that the picture has before its extension.
fn counted(name: &str) -> (&str, Option<&str>) {
    name.strip_suffix(')')
        .and_then(|prefix| prefix.rsplit_once('('))
        .filter(|(_, count)| !count.is_empty() && count.bytes().all(|c| c.is_ascii_digit()))
        .map_or((name, None), |(rest, count)| (rest, Some(count)))
}
/// Whether `name` is the file `title` names, as an export may write it: cut before the extension, a character the
/// file system refuses written as `_`.
fn written(title: &str, name: &str) -> bool {
    let (Some((stem, ext)), Some((full, kind))) = (name.rsplit_once('.'), title.rsplit_once('.'))
    else {
        return title == name;
    };
    let mut full = full.chars();
    ext == kind
        && !stem.is_empty()
        && stem.chars().all(|c| {
            full.next()
                .is_some_and(|t| t == c || c == '_' && !t.is_alphanumeric())
        })
}
fn candidate(path: &str, title: &str, names: &Index) -> Option<i32> {
    let (folder, name) = split(path);
    let raw = name.strip_suffix(".json")?;
    // The number stands behind the note's addition or before it.
    let (rest, mut count) = counted(raw);
    let mut base = rest
        .rsplit_once('.')
        .filter(|(_, tail)| "supplemental-metadata".starts_with(tail))
        .map_or(rest, |v| v.0);
    if count.is_none() {
        (base, count) = counted(base);
    }
    let moved = count
        .zip(base.rsplit_once('.'))
        .map(|(count, (stem, ext))| format!("{stem}({count}).{ext}"));
    if count.is_some() && moved.is_none() {
        base = raw;
    }
    let wanted = moved.as_deref().unwrap_or(base);
    let lookup = |name: &str| names.get(&format!("{folder}/{name}"));
    let unique = |items: &Vec<i32>| {
        if items.len() == 1 {
            items.first().copied()
        } else {
            None
        }
    };
    if let Some(exact) = lookup(wanted) {
        return (title.is_empty() || title == wanted || written(title, base))
            .then(|| unique(exact))
            .flatten();
    }
    if moved.is_some()
        || title.contains('/')
        || base.is_empty()
        || !(title.starts_with(base) || written(title, base))
    {
        return None;
    }
    // The note's own name is cut: its title names the picture.
    if let Some(found) = lookup(title) {
        return unique(found);
    }
    // Picture and note name are both cut: both begin the full title, and only one picture may.
    let (stem, ext) = title.rsplit_once('.').filter(|_| base != title)?;
    let mut found = stem.char_indices().skip(1).filter_map(|(end, _)| {
        let name = format!("{}.{ext}", &stem[..end]);
        (name.chars().count() >= base.chars().count())
            .then(|| lookup(&name))
            .flatten()
    });
    match (found.next(), found.next()) {
        (Some(only), None) => unique(only),
        _ => None,
    }
}

/// A file name as `written` compares it, a little more generously: every character a file system may refuse is `_`.
fn loose(name: &str) -> String {
    name.chars()
        .map(|c| {
            if c.is_alphanumeric() || c == '.' {
                c
            } else {
                '_'
            }
        })
        .collect()
}
/// The names a picture of the delivery may be asked for: its own, and without its counter.
fn keys(name: &str) -> impl Iterator<Item = String> {
    let plain = name.rsplit_once('.').and_then(|(stem, ext)| {
        let (rest, count) = counted(stem);
        count.map(|_| loose(&format!("{rest}.{ext}")))
    });
    [Some(loose(name)), plain].into_iter().flatten()
}
/// Whether no picture of the delivery, taken over or not, can be the one a note names: not under that name, not cut
/// short, not with a counter. `pictures` holds their `keys`.
fn absent(title: &str, pictures: &HashSet<String>) -> bool {
    if title.is_empty() {
        return false;
    }
    let title = loose(title);
    let Some((stem, ext)) = title.rsplit_once('.') else {
        return !pictures.contains(&title);
    };
    !stem
        .char_indices()
        .any(|(at, c)| pictures.contains(&format!("{}.{ext}", &stem[..at + c.len_utf8()])))
}

impl Delivery<'_> {
    /// In the order their first picture arrived: the same in every turn, and a place in it names no content.
    /// Also the notes whose picture is not in the delivery.
    pub async fn groups(&self) -> Result<(Vec<Group>, Vec<i32>), ApiError> {
        let mut names = Index::new();
        let mut albums: HashMap<String, Vec<(i32, String)>> = HashMap::new();
        // The same content under the same path is one picture, one note, one album, however often it arrived.
        let mut seen = HashSet::new();
        let mut proposals = Vec::new();
        let mut media = Vec::new();
        let mut pictures = HashSet::new();
        let mut orphans = Vec::new();
        let mut after = -1;
        loop {
            let mut tx = self.transaction().await?;
            // A note whose picture was passed over or deleted keeps little of what it said (`None`).
            let page:Vec<(i32,String,String,Option<String>,String)>=sqlx::query_as("SELECT position,path,coalesce(role,''),CASE WHEN role='media' THEN coalesce(sha256,'') WHEN state<>'skipped' THEN md5(facts::text) END,coalesce(facts->>'title','') FROM photo_import_items WHERE import_id=$1 AND position>$2 AND (role IS NOT NULL OR mime<>'') ORDER BY position LIMIT 1024")
            .bind(self.import).bind(after).fetch_all(tx.connection()).await?;
            tx.commit().await?;
            if page.is_empty() {
                break;
            }
            for (pos, path, role, hash, title) in page {
                after = pos;
                let path: String = path.nfc().collect();
                let (dir, name) = split(&path);
                if matches!(role.as_str(), "" | "media") {
                    pictures.extend(keys(name));
                }
                match role.as_str() {
                    "media" => {
                        let hash = hash.unwrap_or_default();
                        if seen.insert((path.clone(), hash.clone())) {
                            names.entry(format!("{dir}/{name}")).or_default().push(pos);
                        }
                        media.push((pos, dir.to_owned(), hash));
                    }
                    "note" => proposals.push((pos, path, title.nfc().collect::<String>(), hash)),
                    "album" => albums.entry(dir.to_owned()).or_default().push((pos, title)),
                    _ => {}
                }
            }
        }
        let mut reverse: HashMap<i32, Vec<(i32, Option<String>)>> = HashMap::new();
        for (pos, path, title, said) in proposals {
            if let Some(target) = candidate(&path, &title, &names) {
                reverse.entry(target).or_default().push((pos, said));
            } else if absent(&title, &pictures) {
                orphans.push(pos);
            }
        }
        let mut groups: BTreeMap<String, Group> = BTreeMap::new();
        for (pos, dir, hash) in media {
            let group = groups.entry(hash).or_default();
            group.media.push(pos);
            if let Some(notes) = reverse.remove(&pos) {
                let said: HashSet<_> = notes.iter().filter_map(|note| note.1.as_ref()).collect();
                if said.len() <= 1 {
                    // What a full note says counts before what is left of an earlier one.
                    for (position, whole) in &notes {
                        if whole.is_some() || said.is_empty() {
                            group.notes.push(*position);
                        } else {
                            group.unclear.push(*position);
                        }
                    }
                } else {
                    let notes = notes.iter().map(|note| note.0);
                    group.ambiguous = true;
                    group.unclear.extend(notes);
                }
            }
            if let Some(list) = albums.get(&dir) {
                if list.iter().all(|album| album.1 == list[0].1) {
                    group.albums.extend(list.iter().cloned());
                } else {
                    group.ambiguous = true;
                }
            }
        }
        let mut groups: Vec<Group> = groups.into_values().collect();
        groups.sort_by_key(|group| group.media[0]);
        Ok((groups, orphans))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_picture_is_missing_only_when_none_can_be_the_one_named() {
        let pictures = ["IMG(1).png", "Ausflug an den.png"]
            .into_iter()
            .flat_map(keys)
            .collect();
        assert!(absent("boot.png", &pictures));
        for title in ["IMG.png", "IMG(1).png", "Ausflug an den langen See.png", ""] {
            assert!(!absent(title, &pictures), "{title}");
        }
    }

    #[test]
    fn notes_find_the_picture_the_export_named_them_for_or_none() {
        let long = "Ausflug an den langen See im Sommer.png";
        let cut = "Ausflug an den langen Se.png";
        for (images, note, title, expected) in [
            (
                &["IMG.png", "IMG(1).png"][..],
                "IMG.png.supplemental-metadata(1).json",
                "IMG.png",
                Some("IMG(1).png"),
            ),
            (
                &["IMG.png", "IMG(1).png"],
                "IMG.png.supplemental-me(1).json",
                "IMG.png",
                Some("IMG(1).png"),
            ),
            (
                &["IMG.png", "IMG(1).png"],
                "IMG.png(1).json",
                "IMG.png",
                Some("IMG(1).png"),
            ),
            (&["IMG.png"], "IMG.png..json", "IMG.png", Some("IMG.png")),
            (&["a_b.png"], "a_b.png.json", "a?b.png", Some("a_b.png")),
            (&[cut], "Ausflug an den langen Se.png.json", long, Some(cut)),
            (&[cut], "Ausflug an den langen See.json", long, Some(cut)),
            (&[cut], "Ausflug an den langen See im.json", long, Some(cut)),
            (
                &["Ausflug an den langen Se(1).png"],
                "Ausflug an den langen Se.png(1).json",
                long,
                Some("Ausflug an den langen Se(1).png"),
            ),
            // A picture that is not there is never replaced by one whose name merely begins the same.
            (&["IMG.png"], "IMG_2020.png.json", "IMG_2020.png", None),
            (&["IMG.png"], "IMG_2020.pn.json", "IMG_2020.png", None),
            (&["IMG.png"], "IMG.png.json", "other.png", None),
            (&["a_b.png"], "a_b.png.json", "axb.png", None),
            (
                &[cut, "Ausflug an den langen See.png"],
                "Ausflug an den lange.json",
                long,
                None,
            ),
        ] {
            let mut names = Index::new();
            for (position, name) in images.iter().enumerate() {
                names
                    .entry(format!("Jahr/{name}"))
                    .or_default()
                    .push(position as i32);
            }
            let found =
                candidate(&format!("Jahr/{note}"), title, &names).map(|i| images[i as usize]);
            assert_eq!(found, expected, "{note} {title}");
        }
    }
}
