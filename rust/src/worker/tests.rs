use super::jobs;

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
        "observations",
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
