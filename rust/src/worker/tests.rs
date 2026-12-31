use super::{clock::job_of, jobs};

#[tokio::test]
async fn consumer_exit_is_observed_without_waiting_for_other_queues() {
    for panic in [false, true] {
        let mut tasks = vec![
            tokio::spawn(std::future::pending()),
            tokio::spawn(async move {
                assert!(!panic, "injected consumer panic");
            }),
        ];
        let (index, result) = tokio::time::timeout(
            std::time::Duration::from_secs(1),
            super::next_exit(&mut tasks),
        )
        .await
        .unwrap();
        assert_eq!(index, 1);
        assert_eq!(result.is_err(), panic);
        tasks[0].abort();
    }
}

#[test]
fn every_queue_has_an_owner_and_one_spec() {
    let names: Vec<_> = jobs::specs().iter().map(|s| s.queue).collect();
    let mut unique = names.clone();
    unique.sort_unstable();
    unique.dedup();
    assert_eq!(names.len(), unique.len());
    for queue in [
        "default",
        "photo-previews",
        "inbox",
        "inbox-sync",
        "calendar-sync",
        "document-previews",
    ] {
        assert!(names.contains(&queue), "{queue}");
    }
}

#[test]
fn schema_is_the_pinned_procrastinate_release() {
    assert!(super::QUEUE_SCHEMA.contains("CREATE FUNCTION procrastinate_fetch_job_v2("));
    assert!(
        super::QUEUE_SCHEMA.contains("CREATE FUNCTION procrastinate_prune_stalled_workers_v1(")
    );
}

#[test]
fn the_models_that_are_heavy_run_one_task_at_a_time_and_every_other_task_does_not_wait_for_them() {
    let edit = |operation| job_of("photo_edit", false, operation).1;
    // Picture editing with a model: cutout, upscale and restore share one lock, whoever asks.
    for operation in ["cutout", "upscale", "restore"] {
        assert_eq!(
            edit(Some(operation)).as_deref(),
            Some("photo-editing"),
            "{operation}"
        );
    }
    // The light edits load no model and wait for nobody: the mask brush, and turn, crop and colours (no operation).
    assert_eq!(edit(Some("mask")), None);
    assert_eq!(edit(None), None);
    let lock = |kind, spoken| job_of(kind, spoken, None).1;
    // The speech models keep theirs; a spoken project output is a synthesis.
    assert_eq!(
        lock("transcription", false).as_deref(),
        Some("speech-recognition")
    );
    assert_eq!(lock("speech", false).as_deref(), Some("speech-synthesis"));
    assert_eq!(lock("assistant", true).as_deref(), Some("speech-synthesis"));
    // Nothing else is held back by them; the other picture jobs have their own limits.
    for kind in [
        "assistant",
        "photo_process",
        "photo_analyze",
        "photo_ocr",
        "photo_import",
    ] {
        assert_eq!(lock(kind, false), None, "{kind}");
    }
    assert_ne!(edit(Some("cutout")), lock("speech", false));
    assert_eq!(
        job_of("photo_edit", false, Some("cutout")).0,
        "lumen.execute"
    );
}

#[test]
fn the_places_follow_the_memory_and_one_account_leaves_some_for_the_others() {
    const GIB: u64 = 1024 * 1024 * 1024;
    // Never none, never fewer than the three of before in the 4 GiB of Compose, thirty questions' worth with 10 GiB.
    assert_eq!(jobs::carried(GIB), 1);
    assert!(jobs::carried(4 * GIB) >= 3);
    assert!(jobs::carried(6 * GIB) >= 12);
    assert!(jobs::carried(10 * GIB) >= 28);
    // A large worker stops where it was measured.
    assert_eq!(jobs::carried(64 * GIB), jobs::MOST);
    assert_eq!([1, 2, 3, 4, 8, 32].map(jobs::share), [1, 2, 3, 3, 6, 24]);
}

/// A machine that dies hard sends no goodbye: its clock session stays in PostgreSQL and keeps the clock lock, and the
/// next worker never leads. PostgreSQL gives the session up after about a minute only if the session asks it to.
#[tokio::test]
async fn the_clock_session_has_postgresql_look_for_a_silent_peer() {
    let Ok(url) = std::env::var("LUMEN_TEST_DATABASE_URL") else {
        eprintln!("LUMEN_TEST_DATABASE_URL is not set: skipped");
        return;
    };
    let mut lock = super::clock::leader(&url)
        .await
        .expect("no other clock in this database");
    let set: Vec<(String, String)> = sqlx::query_as(
        "SELECT name, setting FROM pg_settings WHERE name LIKE 'tcp\\_%' ORDER BY name",
    )
    .fetch_all(&mut lock)
    .await
    .unwrap();
    let set: Vec<(&str, &str)> = set.iter().map(|(n, v)| (n.as_str(), v.as_str())).collect();
    assert_eq!(
        set,
        [
            ("tcp_keepalives_count", "3"),
            ("tcp_keepalives_idle", "30"),
            ("tcp_keepalives_interval", "10"),
            ("tcp_user_timeout", "60000"),
        ]
    );
}
