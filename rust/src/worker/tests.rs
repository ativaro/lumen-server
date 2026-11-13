use super::jobs;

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
