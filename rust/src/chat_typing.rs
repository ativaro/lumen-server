//! Chat & Meet: who is writing right now. A signal is never stored: it goes from the writer's request to the
//! views that have this chat open in this process, and a few seconds later it counts no more (the page forgets it).
//! There is no table, no event row and no wake-up of streams that are not on this chat: a chat of 70 costs one
//! small frame to each view that is looking at it. Membership is the right, as for writing: whoever is not in the
//! chat can neither signal nor watch, and a view ends once its person is no longer in it.
// one process (the chart runs one replica): with more, a signal would reach only the views of its own
// replica. Carry it over a PostgreSQL notification then, as `events.rs` does for the account streams.

use crate::{
    access::Database,
    api::ApiError,
    chat::{begin, input, room},
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method},
    response::{
        IntoResponse, Response,
        sse::{Event, KeepAlive, Sse},
    },
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    collections::HashMap,
    convert::Infallible,
    sync::{Mutex, OnceLock},
    time::{Duration, Instant},
};
use tokio::sync::broadcast::{self, error::RecvError};
use uuid::Uuid;

/// How often a view asks whether its person is still in the chat.
const RECHECK: Duration = Duration::from_secs(10);
/// Signals a slow view may fall behind by before it skips some; the writers repeat themselves anyway.
const BEHIND: usize = 16;

type Views = Mutex<HashMap<Uuid, broadcast::Sender<Uuid>>>;

fn views() -> &'static Views {
    static VIEWS: OnceLock<Views> = OnceLock::new();
    VIEWS.get_or_init(Default::default)
}

/// One open view of a chat. The chat has an entry as long as one is open.
struct View {
    chat: Uuid,
    signals: broadcast::Receiver<Uuid>,
}

impl View {
    fn open(chat: Uuid) -> Self {
        let mut views = views().lock().expect("chat views");
        let signals = views
            .entry(chat)
            .or_insert_with(|| broadcast::channel(BEHIND).0)
            .subscribe();
        Self { chat, signals }
    }
}

impl Drop for View {
    fn drop(&mut self) {
        let mut views = views().lock().expect("chat views");
        // This view's own receiver is still counted here.
        if views
            .get(&self.chat)
            .is_some_and(|signals| signals.receiver_count() <= 1)
        {
            views.remove(&self.chat);
        }
    }
}

/// `who` is writing in `chat`: told to the open views, if there are any.
fn signal(chat: Uuid, who: Uuid) {
    if let Some(signals) = views().lock().expect("chat views").get(&chat) {
        let _ = signals.send(who);
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Writing {}

/// The caller is in the chat, so this is a member's signal; whoever may write there may say they do.
async fn member(
    db: &Database,
    headers: &HeaderMap,
    chat: Uuid,
    method: Method,
) -> Result<Uuid, ApiError> {
    let mut tx = begin(db, headers, method).await?;
    room(&mut tx, chat).await?;
    let me = tx.session.id;
    tx.commit().await?;
    Ok(me)
}

/// The caller is writing in this chat; the page says so again every few seconds while she does.
pub(crate) async fn write(
    State(db): State<Database>,
    Path(chat): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, _, _slot) = input::<Writing>(&db, request).await?;
    let me = member(&db, &headers, chat, Method::POST).await?;
    signal(chat, me);
    Ok(Json(json!({"id": chat})))
}

struct Watch {
    db: Database,
    headers: HeaderMap,
    chat: Uuid,
    me: Uuid,
    view: View,
    checked: Instant,
    done: bool,
}

/// The id of each person who writes in this chat, one frame for each signal, never the caller's own.
pub(crate) async fn watch(
    State(db): State<Database>,
    Path(chat): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let me = member(&db, &headers, chat, Method::GET).await?;
    let state = Watch {
        db,
        headers,
        chat,
        me,
        view: View::open(chat),
        checked: Instant::now(),
        done: false,
    };
    let stream = futures_util::stream::unfold(state, |mut s| async move {
        if s.done {
            return None;
        }
        loop {
            if s.checked.elapsed() >= RECHECK {
                match member(&s.db, &s.headers, s.chat, Method::GET).await {
                    Ok(_) => s.checked = Instant::now(),
                    Err(error) if error.0.is_client_error() => {
                        s.done = true;
                        return Some((
                            Ok::<_, Infallible>(Event::default().event("revoked").data("{}")),
                            s,
                        ));
                    }
                    // A failing backend closes the stream; the page opens it again.
                    Err(_) => return None,
                }
            }
            let wait = RECHECK.saturating_sub(s.checked.elapsed());
            match tokio::time::timeout(wait, s.view.signals.recv()).await {
                Ok(Ok(who)) if who != s.me => {
                    return Some((Ok(Event::default().data(who.to_string())), s));
                }
                Ok(Err(RecvError::Closed)) => return None,
                // Her own signal, one a slow view missed, or time to look again.
                _ => {}
            }
        }
    });
    Ok((
        [("X-Accel-Buffering", "no"), ("Cache-Control", "no-store")],
        Sse::new(stream).keep_alive(KeepAlive::new().interval(Duration::from_secs(15))),
    )
        .into_response())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn told(view: &mut View) -> Vec<Uuid> {
        std::iter::from_fn(|| view.signals.try_recv().ok()).collect()
    }

    #[test]
    fn a_signal_reaches_the_open_views_of_its_chat_and_leaves_nothing_behind() {
        let (chat, other, anna) = (Uuid::new_v4(), Uuid::new_v4(), Uuid::new_v4());
        signal(chat, anna); // nobody looks: no entry, nothing kept
        assert!(!views().lock().unwrap().contains_key(&chat));
        let (mut first, mut second, mut elsewhere) =
            (View::open(chat), View::open(chat), View::open(other));
        signal(chat, anna);
        assert_eq!(told(&mut first), [anna]);
        assert_eq!(told(&mut second), [anna]);
        assert!(
            told(&mut elsewhere).is_empty(),
            "another chat hears nothing"
        );
        drop(first);
        assert!(
            views().lock().unwrap().contains_key(&chat),
            "one view is still open"
        );
        drop(second);
        assert!(
            !views().lock().unwrap().contains_key(&chat),
            "the last one takes the entry along"
        );
        assert!(views().lock().unwrap().contains_key(&other));
        drop(elsewhere);
        assert!(!views().lock().unwrap().contains_key(&other));
    }

    #[test]
    fn a_view_that_falls_far_behind_skips_and_goes_on() {
        let (chat, anna) = (Uuid::new_v4(), Uuid::new_v4());
        let mut view = View::open(chat);
        (0..BEHIND * 3).for_each(|_| signal(chat, anna));
        assert!(matches!(
            view.signals.try_recv(),
            Err(broadcast::error::TryRecvError::Lagged(_))
        ));
        assert_eq!(
            told(&mut view).len(),
            BEHIND,
            "what was kept is still there"
        );
    }
}
