//! Automatic Photos scheduling for the native worker clock; no HTTP or model-callable endpoint.
use crate::{access::Database, api::ApiError, worker::clock::Pace};
use std::{
    collections::{HashMap, VecDeque},
    time::Instant,
};
use uuid::Uuid;

pub(crate) const IN_LIBRARY: &str = concat!(
    "f.folder_id IN (",
    include_str!("access/photo_folders.sql"),
    ")"
);

pub fn with_history(sql: &str, analysis: &'static str) -> String {
    sql.replace("{due}", include_str!("access/photo_due.sql"))
        .replace("{history}", include_str!("access/photo_history.sql"))
        .replace("{analysis}", analysis)
}

pub(crate) fn candidates_sql() -> String {
    let sql = include_str!("access/photo_candidates.sql")
        .replace("{open}", include_str!("access/photo_open.sql"))
        .replace("{folders}", include_str!("access/photo_folders.sql"))
        .replace("{each}", "50");
    with_history(&sql, "$3")
}

/// Photo jobs in work at the same time, each for somebody else.
const PLACES: usize = 2;

/// Open photos of one person, oldest first. `true`: the preview is there, the analysis is open.
pub(crate) type Photos = VecDeque<(Uuid, bool)>;

/// What the last look over the libraries found and nobody has begun. A look passes every photo that is done, so it
/// takes as long as the libraries are large; a photo may not. One look therefore serves many photos. A photo from here
/// is checked again before it becomes a job (`photo_submit::background`).
#[derive(Default)]
pub(crate) struct Open {
    people: Vec<(Uuid, Photos)>,
    /// When each person was last served: they take turns, also from one look to the next.
    served: HashMap<Uuid, Instant>,
    /// Whether a job ran since the last look. Then more is open once somebody's photos from here are used up: those
    /// the look did not name any more, or the analysis after the preview.
    worked: bool,
    pace: Pace,
}

impl Open {
    /// The next photo of somebody without a job: previews before analyses, then whoever has waited longest.
    fn next(&mut self, busy: &[Uuid]) -> Option<(Uuid, Uuid, bool)> {
        let Self { people, served, .. } = self;
        let (actor, photos) = people
            .iter_mut()
            .filter(|(actor, photos)| !photos.is_empty() && !busy.contains(actor))
            .min_by_key(|(actor, photos)| (photos[0].1, served.get(actor).copied()))?;
        let (file, analysis) = photos.pop_front()?;
        Some((file, *actor, analysis))
    }

    fn used_up(&self) -> bool {
        self.people.is_empty() || self.people.iter().any(|(_, photos)| photos.is_empty())
    }
}

pub(crate) async fn produce(
    db: &Database,
    analysis: bool,
    open: &mut Open,
) -> Result<bool, ApiError> {
    let Some(mut permit) = db.photo_schedule().await? else {
        return Ok(false);
    };
    if permit.busy.len() >= PLACES {
        return Ok(false);
    }
    open.worked |= !permit.busy.is_empty();
    open.pace.busy = open.worked && open.used_up();
    if open.pace.due(db).await? {
        let began = Instant::now();
        let found = permit.look(analysis).await;
        open.pace = Pace::after(began, false);
        open.worked = !permit.busy.is_empty();
        open.people = found?;
    }
    let mut created = false;
    while permit.busy.len() < PLACES
        && let Some((file, actor, analysis)) = open.next(&permit.busy)
    {
        match crate::photo_submit::background(db, file, actor, analysis).await {
            Ok(true) => {
                open.served.insert(actor, Instant::now());
                open.worked = true;
                permit.busy.push(actor);
                created = true;
            }
            Ok(false) => {}
            Err(ApiError(code, _)) if matches!(code.as_u16(), 403 | 404 | 409 | 422) => {}
            Err(error) => return Err(error),
        }
    }
    Ok(created)
}

#[test]
fn people_take_turns_and_one_look_serves_many_photos() {
    let [a, b, c] = [1, 2, 3].map(Uuid::from_u128);
    let photos = |ids: &[u128], analysis| -> Photos {
        ids.iter()
            .map(|id| (Uuid::from_u128(*id), analysis))
            .collect()
    };
    let mut open = Open {
        people: vec![
            (a, photos(&[10, 11], true)),
            (b, photos(&[20, 21], false)),
            (c, photos(&[30], false)),
        ],
        ..Open::default()
    };
    let mut take = |busy: &[Uuid]| {
        let (file, actor, _) = open.next(busy)?;
        open.served.insert(actor, Instant::now());
        Some((file.as_u128(), open.used_up()))
    };
    // Previews first, in turn; nobody has two at once; a person who is busy does not hold up the others.
    assert_eq!(take(&[]), Some((20, false)));
    assert_eq!(take(&[b]), Some((30, true)));
    assert_eq!(take(&[b, c]), Some((10, true)));
    assert_eq!(take(&[a]), Some((21, true)));
    assert_eq!(take(&[a, b]), None);
    assert_eq!(take(&[]), Some((11, true)));
    assert_eq!(take(&[]), None);
}
