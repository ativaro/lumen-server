use super::{clock::job_of, jobs};
use uuid::Uuid;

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
        "watch-sources",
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
    let edit = |operation| job_of("photo_edit", Uuid::nil(), false, operation).1;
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
    let lock = |kind, spoken| job_of(kind, Uuid::nil(), spoken, None).1;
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
    // Every job is the one executor, only learning has its own task.
    assert_eq!(
        job_of("photo_edit", Uuid::nil(), false, Some("cutout")).0,
        "lumen.execute"
    );
}
