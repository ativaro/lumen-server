//! Automatic Photos scheduling for the native worker clock; no HTTP or model-callable endpoint.
use crate::{access::Database, api::ApiError, worker::clock::Pace};
use std::{
    collections::{HashMap, VecDeque},
    time::{Duration, Instant},
};
use uuid::Uuid;

pub(crate) const IN_LIBRARY: &str = concat!(
    "f.folder_id IN (",
    include_str!("access/photo_folders.sql"),
    ")"
);

/// The last three parts use the same photo_analyze job, permissions and retry policy.
#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub(crate) enum Part {
    Preview,
    Analysis,
    Vector,
    Words,
}

impl Part {
    pub(crate) fn key(self) -> &'static str {
        match self {
            Self::Preview => "preview",
            Self::Analysis => "analysis",
            Self::Vector => "vector",
            Self::Words => "words",
        }
    }

    pub(crate) fn backfill(self) -> bool {
        matches!(self, Self::Vector | Self::Words)
    }
}

pub fn with_history(sql: &str, part: &'static str) -> String {
    sql.replace("{due}", include_str!("access/photo_due.sql"))
        .replace("{history}", include_str!("access/photo_history.sql"))
        .replace("{part}", part)
}

pub(crate) fn candidates_sql(part: Part) -> String {
    let source = if part.backfill() {
        include_str!("access/photo_unsearched.sql")
    } else {
        include_str!("access/photo_candidates.sql")
    };
    let sql = source
        .replace("{libraries}", include_str!("access/photo_libraries.sql"))
        .replace("{open}", include_str!("access/photo_open.sql"))
        .replace("{folders}", include_str!("access/photo_folders.sql"))
        .replace("{each}", "50");
    with_history(&sql, "$3")
}

/// No second job when even the short admission check takes as long as a consent poll.
pub(crate) const SLOW: std::time::Duration = std::time::Duration::from_millis(200);

/// How long the pass over old photos leaves one alone that it could not read.
const RETRY: Duration = Duration::from_secs(3600);

/// One kind of work per person per look, in index order.
pub(crate) type Photos = VecDeque<(Uuid, Part)>;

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
    capture_after: Uuid,
    /// Old photos that could not be read, and since when: without this a damaged file is read whole, again and again.
    failed: Vec<Uuid>,
    failed_since: Option<Instant>,
    pub(crate) refreshing: bool,
}

impl Open {
    /// Give a place to whoever has fewest, then to who waited longest, and only then previews before analyses: one
    /// person's import must not hold back everybody else's analysis. Each person's own previews come first (`look`).
    fn next(
        &mut self,
        busy: &[Uuid],
        running: &[(Uuid, Part)],
        backfill: bool,
    ) -> Option<(Uuid, Uuid, Part)> {
        let Self { people, served, .. } = self;
        let (actor, photos) = people
            .iter_mut()
            .filter(|(actor, photos)| {
                !photos.is_empty()
                    && photos[0].1.backfill() == backfill
                    && (!busy.contains(actor)
                        || running.iter().any(|(id, part)| {
                            id == actor && (*part == photos[0].1 || part.backfill() && !backfill)
                        }))
            })
            .min_by_key(|(actor, photos)| {
                (
                    photos[0].1 == Part::Words,
                    busy.iter().filter(|p| *p == actor).count(),
                    served.get(actor).copied(),
                    photos[0].1,
                )
            })?;
        let (file, part) = photos.pop_front()?;
        Some((file, *actor, part))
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
    open.refreshing = false;
    if crate::server_updates::hold_photos().await {
        return Ok(false);
    }
    let began = Instant::now();
    let Some(mut permit) = db.photo_schedule().await? else {
        return Ok(false);
    };
    if permit.working >= crate::worker::jobs::photo_places() {
        return Ok(false);
    }
    let places = db.photo_lanes(None, began).await?;
    if permit.working >= places {
        return Ok(false);
    }
    open.worked |= permit.working > 0;
    open.pace.busy = open.worked && open.used_up();
    if open.pace.due(db).await? {
        let began = Instant::now();
        let found = permit.look(analysis).await;
        open.pace = Pace::after(began, false);
        open.worked = permit.working > 0;
        open.people = found?;
    }
    let mut created = false;
    for backfill in [false, true] {
        while permit.working < places
            && let Some((file, actor, part)) = open.next(&permit.busy, &permit.running, backfill)
        {
            match crate::photo_submit::background(db, file, actor, part).await {
                Ok(true) => {
                    open.served.insert(actor, Instant::now());
                    open.worked = true;
                    permit.busy.push(actor);
                    permit.working += 1;
                    created = true;
                }
                Ok(false) => {}
                Err(ApiError(code, _)) if matches!(code.as_u16(), 403 | 404 | 409 | 422) => {}
                Err(error) => return Err(error),
            }
        }
        if backfill || permit.working >= places {
            break;
        }
        // Even one free lane gets a chance to read a new video's clock.
        if open.failed_since.is_some_and(|at| at.elapsed() >= RETRY) {
            open.failed.clear();
            open.failed_since = None;
        }
        if let Some((file, actor)) = permit.capture(open.capture_after, &open.failed).await? {
            open.capture_after = file;
            open.refreshing = true;
            // The clock has one holder across replicas, also during the read.
            let read = crate::photo_capture::refresh(db, file, actor).await;
            if crate::worker::clock::report("photo metadata", read).is_none() {
                open.failed.push(file);
                open.failed_since.get_or_insert_with(Instant::now);
            }
            break;
        }
        open.capture_after = Uuid::nil();
    }
    Ok(created)
}

#[test]
fn people_take_turns_and_one_look_serves_many_photos() {
    let [a, b, c] = [1, 2, 3].map(Uuid::from_u128);
    let photos = |ids: &[u128], analysis: bool| -> Photos {
        ids.iter()
            .map(|id| {
                (
                    Uuid::from_u128(*id),
                    if analysis {
                        Part::Analysis
                    } else {
                        Part::Preview
                    },
                )
            })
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
        let (file, actor, _) = open.next(busy, &[], false)?;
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

    // A's open previews do not hold back B's analyses: the second lane is B's, and on one lane they take turns.
    let mut open = Open {
        people: vec![
            (a, photos(&[10, 11, 12], false)),
            (b, photos(&[20, 21], true)),
        ],
        ..Open::default()
    };
    let mut take = |busy: &[Uuid], running: &[(Uuid, Part)]| {
        let (_, actor, _) = open.next(busy, running, false)?;
        open.served.insert(actor, Instant::now());
        Some(actor)
    };
    assert_eq!(take(&[], &[]), Some(a));
    assert_eq!(take(&[a], &[(a, Part::Preview)]), Some(b));
    assert_eq!(take(&[], &[]), Some(a));
    assert_eq!(take(&[], &[]), Some(b));
}
