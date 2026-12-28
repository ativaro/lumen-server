use super::*;
use std::{env, sync::Arc};

#[test]
fn only_a_meeting_that_still_rings_is_marked_for_the_phone() {
    let marked = |origin: Value| {
        payload(&json!({"origin": origin}), 7, "Neu", "https://lumen", 0)["aps"]["category"].clone()
    };
    let at = |seconds: i64| {
        let now = jiff::Timestamp::now().as_second();
        jiff::Timestamp::from_second(now + seconds)
            .unwrap()
            .to_string()
    };
    assert_eq!(marked(json!({"kind":"chat","ring":at(40)})), "lumen_ring");
    assert_eq!(marked(json!({"kind":"chat","ring":at(-1)})), Value::Null);
    assert_eq!(marked(json!({"kind":"chat"})), Value::Null);
}

#[test]
fn the_hint_carries_the_unread_number_for_the_icon_and_nothing_else_of_the_notice() {
    let notice = json!({"title":"Private subject","body":"Private message","origin":{"kind":"chat","sender":"Mira"}});
    // 0 is sent as 0: it is what empties the icon.
    for unread in [0_i64, 1, 7] {
        assert_eq!(
            payload(&notice, 7, "Neu", "https://lumen", unread),
            json!({"aps":{"alert":"Neu","sound":"default","badge":unread},"lumen_notification_id":"7","lumen_origin":"https://lumen"})
        );
    }
}

#[test]
fn a_name_is_shown_on_one_line_and_cut_cleanly() {
    assert_eq!(shown("Umzug Büro"), "Umzug Büro");
    assert_eq!(shown("  Mira \n\t\u{7}Weber  "), "Mira Weber");
    let long = format!("{} {}", "Ö".repeat(30), "🙂".repeat(40));
    let cut = shown(&long);
    assert_eq!(cut.chars().count(), NAME);
    assert!(cut.ends_with('…') && !cut.contains(" …"));
    assert_eq!(shown(&"x".repeat(NAME)), "x".repeat(NAME));
    assert_eq!(shown(&"x".repeat(NAME + 1)).chars().count(), NAME);
    assert_eq!(shown("\u{7}"), "");
}

#[tokio::test]
#[ignore = "Requires the existing isolated PostgreSQL runner and synthetic push fixture"]
async fn database_delivery_contract() {
    let user: Uuid = env::var("LUMEN_TEST_PUSH_USER").unwrap().parse().unwrap();
    let device: Uuid = env::var("LUMEN_TEST_PUSH_DEVICE").unwrap().parse().unwrap();
    let id: i64 = env::var("LUMEN_TEST_PUSH_NOTICE").unwrap().parse().unwrap();
    let case = env::var("LUMEN_TEST_PUSH_CASE").unwrap();
    // The number of unread Mitteilungen the app itself counts (`/api/notifications/count`), taken by the test.
    let badge = || -> i64 { env::var("LUMEN_TEST_PUSH_BADGE").unwrap().parse().unwrap() };
    // The words the hint must carry (the fixed sentence unless the test names others) and a piece of the written
    // message that must be nowhere in what Apple is given.
    let alert = env::var("LUMEN_TEST_PUSH_ALERT")
        .unwrap_or_else(|_| "Lumen: Neue Mitteilungen warten auf dich.".into());
    let absent = env::var("LUMEN_TEST_PUSH_ABSENT").ok();
    // The chat the hint can be answered into; empty where it offers no answer.
    let reply = env::var("LUMEN_TEST_PUSH_REPLY").unwrap_or_default();
    let db = Database::connect(
        &env::var("LUMEN_DATABASE_URL").unwrap(),
        "http://testserver",
    )
    .await
    .unwrap();
    let status = match case.as_str() {
        "invalid" => 410,
        "deferred" => 503,
        _ => 200,
    };
    let gate = Arc::new(tokio::sync::Notify::new());
    let (transport, mut captured, server) = crate::push_provider::testing_transport(
        status,
        "{}",
        matches!(
            case.as_str(),
            "new_revision" | "digest_new_revision" | "cancelled"
        )
        .then(|| gate.clone()),
    )
    .await;
    let mut sender = Sender {
        transport,
        ..Default::default()
    };
    if case == "cancelled" {
        {
            let sending = notify(&db, &mut sender, user, id);
            tokio::pin!(sending);
            tokio::select! { request=captured.recv()=>assert!(request.is_some()), result=&mut sending=>panic!("Sender ended before cancellation: {}",result.is_ok()) }
        }
        let mut tx = db.mcp_actor(user).await.unwrap();
        let pending: bool =
            sqlx::query_scalar("SELECT push_pending FROM notifications WHERE id=$1 FOR UPDATE")
                .bind(id)
                .fetch_one(tx.connection())
                .await
                .unwrap();
        assert!(pending);
        tx.commit().await.unwrap();
        gate.notify_one();
        server.abort();
        db.close().await;
        return;
    }
    if case == "disconnect_race" {
        use sqlx::Connection;
        let mut connection = sqlx::PgConnection::connect(&env::var("LUMEN_DATABASE_URL").unwrap())
            .await
            .unwrap();
        let mut locked = connection.begin().await.unwrap();
        sqlx::query("SELECT id FROM devices WHERE id=$1 FOR UPDATE")
            .bind(device)
            .execute(&mut *locked)
            .await
            .unwrap();
        tokio::time::timeout(
            Duration::from_millis(500),
            notify(&db, &mut sender, user, id),
        )
        .await
        .expect("A busy device must defer delivery without waiting for its revocation")
        .ok()
        .unwrap();
        sqlx::query("DELETE FROM sessions WHERE device_id=$1")
            .bind(device)
            .execute(&mut *locked)
            .await
            .unwrap();
        tokio::time::timeout(
            Duration::from_millis(500),
            sqlx::query("DELETE FROM mobile_push_tokens WHERE device_id=$1")
                .bind(device)
                .execute(&mut *locked),
        )
        .await
        .expect("Sender retained a token lock after deferring delivery")
        .unwrap();
        locked.commit().await.unwrap();
        assert!(captured.try_recv().is_err());
        server.abort();
        db.close().await;
        return;
    }
    if case.starts_with("call") {
        notify(&db, &mut sender, user, id).await.ok().unwrap();
        let (headers, path, body) = captured.try_recv().unwrap();
        let payload: Value = serde_json::from_slice(&body).unwrap();
        assert_eq!(payload["lumen_origin"], "https://phone.invalid");
        if case == "call" {
            assert_eq!(headers["apns-push-type"], "voip");
            assert!(path.ends_with(&env::var("LUMEN_TEST_PUSH_VOIP").unwrap()));
            assert_eq!(
                payload["meeting"],
                env::var("LUMEN_TEST_PUSH_MEETING").unwrap()
            );
            assert_eq!(payload["caller"], "Mira");
            assert_eq!(payload["title"], "Umzug Büro");
            assert_eq!(payload["lumen_notification_id"], id.to_string());
            assert!((1..=600).contains(&payload["seconds"].as_i64().unwrap()));
            // PushKit hands the app this payload as it is: Apple does not read an `aps` number there.
            assert!(payload["aps"].is_null());
        } else {
            // Without the right "chat" the phone cannot enter the meeting: it gets the hint.
            assert_eq!(headers["apns-push-type"], "alert");
            assert_eq!(payload["aps"]["category"], "lumen_ring");
            assert_eq!(payload["aps"]["badge"], json!(badge()));
            assert_eq!(payload["aps"]["alert"], alert);
        }
        assert!(!String::from_utf8(body).unwrap().contains("Private"));
        assert!(captured.try_recv().is_err(), "A call replaces the hint");
        let mut tx = db.mcp_actor(user).await.unwrap();
        let pending: bool =
            sqlx::query_scalar("SELECT push_pending FROM notifications WHERE id=$1")
                .bind(id)
                .fetch_one(tx.connection())
                .await
                .unwrap();
        assert!(!pending);
        tx.commit().await.unwrap();
        server.abort();
        db.close().await;
        return;
    }
    if case == "badge" {
        // Every phone of the person gets the same number, and the hint is nothing but the fixed sentence.
        notify(&db, &mut sender, user, id).await.ok().unwrap();
        let mut paths = Vec::new();
        for _ in 0..2 {
            let (_, path, body) = captured.try_recv().unwrap();
            let sent: Value = serde_json::from_slice(&body).unwrap();
            assert_eq!(sent["aps"]["badge"], json!(badge()));
            assert_eq!(
                sent["aps"]["alert"],
                "Lumen: Neue Mitteilungen warten auf dich."
            );
            assert!(!String::from_utf8(body).unwrap().contains("Private"));
            paths.push(path);
        }
        assert_ne!(paths[0], paths[1]);
        assert!(captured.try_recv().is_err());
        server.abort();
        db.close().await;
        return;
    }
    if matches!(case.as_str(), "new_revision" | "digest_new_revision") {
        let sending = notify(&db, &mut sender, user, id);
        tokio::pin!(sending);
        tokio::select! {
            request=captured.recv()=>{assert!(request.is_some());},
            result=&mut sending=>panic!("Sender finished before the controlled provider reply: {}",result.is_ok()),
        }
        let mut tx = db.mcp_actor(user).await.unwrap();
        sqlx::query("UPDATE notifications SET body='Newer result',push_after=clock_timestamp()+interval '1 hour' WHERE id=$1").bind(id).execute(tx.connection()).await.unwrap();
        tx.commit().await.unwrap();
        gate.notify_one();
        sending.await.ok().unwrap();
    } else {
        notify(&db, &mut sender, user, id).await.ok().unwrap();
        let sent = matches!(
            case.as_str(),
            "accepted" | "digest" | "invalid" | "deferred" | "old_reminder"
        );
        if sent {
            let (headers, _, body) = captured.try_recv().unwrap();
            let payload: Value = serde_json::from_slice(&body).unwrap();
            assert_eq!(payload["lumen_notification_id"], id.to_string());
            assert_eq!(payload["aps"]["sound"], "default");
            assert_eq!(payload["aps"]["alert"], alert);
            assert_eq!(payload["aps"]["badge"], json!(badge()));
            assert_eq!(payload["lumen_chat"].as_str().unwrap_or_default(), reply);
            assert_eq!(
                payload["aps"]["category"] == "lumen_chat",
                !reply.is_empty(),
                "{payload}"
            );
            let text = String::from_utf8(body).unwrap();
            assert!(!text.contains("Private"));
            assert!(absent.iter().all(|word| !text.contains(word.as_str())));
            // What Apple is given is the sentence and numbers; the hint stays far below its 4 KB limit.
            assert!(text.len() < 1024, "{text}");
            if case == "digest" {
                assert!(
                    headers["apns-collapse-id"]
                        .to_str()
                        .unwrap()
                        .starts_with("lumen-digest-")
                );
            }
        } else {
            assert!(captured.try_recv().is_err());
        }
    }
    let mut tx = db.mcp_actor(user).await.unwrap();
    let pending: bool = sqlx::query_scalar("SELECT push_pending FROM notifications WHERE id=$1")
        .bind(id)
        .fetch_one(tx.connection())
        .await
        .unwrap();
    assert_eq!(
        pending,
        !matches!(case.as_str(), "accepted" | "digest" | "old_reminder")
    );
    let cipher: Option<String> =
        sqlx::query_scalar("SELECT token_cipher FROM mobile_push_tokens WHERE device_id=$1")
            .bind(device)
            .fetch_one(tx.connection())
            .await
            .unwrap();
    assert_eq!(cipher.is_none(), case == "invalid");
    if case.starts_with("digest") {
        let total: i64 =
            sqlx::query_scalar("SELECT count(*) FROM notifications WHERE push_pending")
                .fetch_one(tx.connection())
                .await
                .unwrap();
        assert_eq!(total, if case == "digest_new_revision" { 1 } else { 0 });
    }
    tx.commit().await.unwrap();
    notify(&db, &mut sender, user, id).await.ok().unwrap();
    assert!(
        captured.try_recv().is_err(),
        "A completed, invalid or backed-off send must not repeat"
    );
    server.abort();
    db.close().await;
}

#[tokio::test]
#[ignore = "Requires the existing isolated PostgreSQL runner and synthetic push fixture"]
async fn vault_hint_contract() {
    let user: Uuid = env::var("LUMEN_TEST_PUSH_USER").unwrap().parse().unwrap();
    let id: Uuid = env::var("LUMEN_TEST_PUSH_IDENTITY")
        .unwrap()
        .parse()
        .unwrap();
    let kind = env::var("LUMEN_TEST_PUSH_KIND").unwrap();
    let case = env::var("LUMEN_TEST_PUSH_CASE").unwrap();
    let db = Database::connect(
        &env::var("LUMEN_DATABASE_URL").unwrap(),
        "http://testserver",
    )
    .await
    .unwrap();
    let (transport, mut captured, server) =
        crate::push_provider::testing_transport(200, "", None).await;
    let mut sender = Sender {
        transport,
        ..Default::default()
    };
    for _ in 0..3 {
        sender.poll(&db).await.ok().unwrap();
    }
    if case == "valid" {
        let kinds = if kind == "both" {
            vec!["unlock", "use"]
        } else {
            vec![kind.as_str()]
        };
        for kind in kinds {
            let (_, path, body) = captured.try_recv().unwrap();
            assert!(
                path.ends_with("abcdef01abcdef01abcdef01abcdef01abcdef01abcdef01abcdef01abcdef01")
            );
            let payload: Value = serde_json::from_slice(&body).unwrap();
            assert_eq!(
                payload[format!("lumen_vault_{kind}_request")],
                id.to_string()
            );
            assert_eq!(payload["aps"]["sound"], "default");
            assert!(!String::from_utf8(body).unwrap().contains("Synthetic API"));
            assert!(sender.sent.contains_key(&(id, kind.to_owned())));
        }
        if kind == "both" {
            let next = db.push_vault_candidates(id, "unlock").await.unwrap();
            assert_eq!(next.len(), 1);
            assert_eq!(next[0].0, id);
            assert_eq!(next[0].2, "use");
        }
    }
    assert!(captured.try_recv().is_err());
    if case == "inactive" {
        server.abort();
        db.close().await;
        return;
    }
    let mut tx = db.mcp_actor(user).await.unwrap();
    let query = if kind == "use" {
        "SELECT state FROM vault_use_requests WHERE id=$1"
    } else {
        "SELECT state FROM vault_unlock_requests WHERE id=$1"
    };
    let state: Option<String> = sqlx::query_scalar(query)
        .bind(id)
        .fetch_optional(tx.connection())
        .await
        .unwrap();
    assert_eq!(
        state.as_deref(),
        if case == "declined" {
            Some("declined")
        } else {
            Some("pending")
        }
    );
    tx.commit().await.unwrap();
    server.abort();
    db.close().await;
}

#[tokio::test]
#[ignore = "Requires the existing isolated PostgreSQL runner and synthetic push fixture"]
async fn pending_notification_contract() {
    let user: Uuid = env::var("LUMEN_TEST_PUSH_USER").unwrap().parse().unwrap();
    let id: i64 = env::var("LUMEN_TEST_PUSH_NOTICE").unwrap().parse().unwrap();
    let db = Database::connect(
        &env::var("LUMEN_DATABASE_URL").unwrap(),
        "http://testserver",
    )
    .await
    .unwrap();
    let mut tx = db.mcp_actor(user).await.unwrap();
    let present = current_notice(&mut tx, id).await.ok().unwrap().is_some();
    tx.commit().await.unwrap();
    println!("LUMEN_TEST_PUSH_PENDING={}", if present { 1 } else { 0 });
    db.close().await;
}

#[tokio::test]
#[ignore = "Requires the existing isolated PostgreSQL runner and synthetic push fixture"]
async fn leader_contract() {
    let db = Database::connect(
        &env::var("LUMEN_DATABASE_URL").unwrap(),
        "http://testserver",
    )
    .await
    .unwrap();
    let (p1, mut a) = db.push_listener().await.unwrap();
    let (p2, mut b) = db.push_listener().await.unwrap();
    let query = "SELECT pg_try_advisory_lock(hashtextextended('lumen-vault-use-push',0))";
    assert!(
        sqlx::query_scalar::<_, bool>(query)
            .fetch_one(&mut a)
            .await
            .unwrap()
    );
    assert!(
        !sqlx::query_scalar::<_, bool>(query)
            .fetch_one(&mut b)
            .await
            .unwrap()
    );
    sqlx::query("SELECT pg_advisory_unlock_all()")
        .execute(&mut a)
        .await
        .unwrap();
    assert!(
        sqlx::query_scalar::<_, bool>(query)
            .fetch_one(&mut b)
            .await
            .unwrap()
    );
    sqlx::query("SELECT pg_advisory_unlock_all()")
        .execute(&mut b)
        .await
        .unwrap();
    let (stop, stopped) = oneshot::channel();
    let task = tokio::spawn(run(db.clone(), stopped));
    let deadline = tokio::time::Instant::now() + Duration::from_secs(3);
    loop {
        if !sqlx::query_scalar::<_, bool>(query)
            .fetch_one(&mut a)
            .await
            .unwrap()
        {
            break;
        }
        sqlx::query("SELECT pg_advisory_unlock_all()")
            .execute(&mut a)
            .await
            .unwrap();
        assert!(
            tokio::time::Instant::now() < deadline,
            "Native sender never acquired its leader lease"
        );
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
    sqlx::query(
        "SELECT pg_notify('lumen_push',repeat('x',256)||g::text) FROM generate_series(1,1000) g",
    )
    .execute(&mut a)
    .await
    .unwrap();
    stop.send(()).unwrap();
    tokio::time::timeout(Duration::from_secs(3), task)
        .await
        .unwrap()
        .unwrap();
    assert!(
        sqlx::query_scalar::<_, bool>(query)
            .fetch_one(&mut a)
            .await
            .unwrap()
    );
    sqlx::query("SELECT pg_advisory_unlock_all()")
        .execute(&mut a)
        .await
        .unwrap();
    drop(a);
    drop(b);
    p1.close().await;
    p2.close().await;
    db.close().await;
}

#[tokio::test]
#[ignore = "Requires the existing isolated PostgreSQL runner"]
async fn pending_cursor_contract() {
    let db = Database::connect(
        &env::var("LUMEN_DATABASE_URL").unwrap(),
        "http://testserver",
    )
    .await
    .unwrap();
    let first = db.push_candidates(0).await.unwrap();
    assert_eq!(first.len(), 20);
    let next = db.push_candidates(first.last().unwrap().0).await.unwrap();
    assert_eq!(next.len(), 1);
    assert!(next[0].0 > first.last().unwrap().0);
    assert!(db.push_candidates(next[0].0).await.unwrap().is_empty());
    assert_eq!(db.push_candidates(0).await.unwrap().len(), 20);
    db.close().await;
}

/// Her phones and browsers in the sender's own pass, driven by `tests/test_rust_web_push.py`: Apple is the stand-in
/// transport, the browser's push service the server of LUMEN_TEST_WEB_PUSH.
#[tokio::test]
#[ignore = "Requires the existing isolated PostgreSQL runner and synthetic push fixture"]
async fn browsers_contract() {
    let user: Uuid = env::var("LUMEN_TEST_PUSH_USER").unwrap().parse().unwrap();
    let id: i64 = env::var("LUMEN_TEST_PUSH_NOTICE").unwrap().parse().unwrap();
    let case = env::var("LUMEN_TEST_PUSH_CASE").unwrap();
    let db = Database::connect(
        &env::var("LUMEN_DATABASE_URL").unwrap(),
        "http://testserver",
    )
    .await
    .unwrap();
    let status = match case.as_str() {
        "phone_busy" => 503,
        // The app was deleted from the phone: Apple says that its token is gone.
        "app_deleted" => 410,
        _ => 200,
    };
    let alert = env::var("LUMEN_TEST_PUSH_ALERT")
        .unwrap_or_else(|_| "Lumen: Neue Mitteilungen warten auf dich.".into());
    let (transport, mut captured, server) =
        crate::push_provider::testing_transport(status, "{}", None).await;
    let mut sender = Sender {
        transport,
        ..Default::default()
    };
    // A second pass, as the next wake of the sender makes it.
    for _ in 0..2 {
        notify(&db, &mut sender, user, id).await.ok().unwrap();
        sender.settle().await;
    }
    let mut phone = 0;
    while let Ok((_, _, body)) = captured.try_recv() {
        let sent: Value = serde_json::from_slice(&body).unwrap();
        assert_eq!(sent["aps"]["alert"], alert);
        phone += 1;
    }
    let mut tx = db.mcp_actor(user).await.unwrap();
    let pending: bool = sqlx::query_scalar("SELECT push_pending FROM notifications WHERE id=$1")
        .bind(id)
        .fetch_one(tx.connection())
        .await
        .unwrap();
    tx.commit().await.unwrap();
    match case.as_str() {
        // Somebody has it: it is done, and a failed browser does not ring the phone again.
        "both" | "browser_fails" | "app_deleted" => assert_eq!((phone, pending), (1, false)),
        // The phone is still owed the notice (and now left alone for a while); the browser has it.
        "phone_busy" => assert_eq!((phone, pending), (1, true)),
        "browser_alone_fails" => assert_eq!((phone, pending), (0, true)),
        // What a run tells about her question goes back to the kind of device she asked it on.
        "phone_asked" | "chosen" => assert_eq!((phone, pending), (1, false)),
        "browser_asked" | "no_app" => assert_eq!((phone, pending), (0, false)),
        other => panic!("{other}"),
    }
    server.abort();
    db.close().await;
}

/// The sender's own step as its loop runs it, driven by `tests/test_rust_web_push.py`: every message the stand-in for
/// Apple got, with the seconds after the start. With LUMEN_TEST_PUSH_NOTICES those notices one after the other.
#[tokio::test]
#[ignore = "Requires the existing isolated PostgreSQL runner and synthetic push fixture"]
async fn poll_contract() {
    let user: Uuid = env::var("LUMEN_TEST_PUSH_USER").unwrap().parse().unwrap();
    let db = Database::connect(
        &env::var("LUMEN_DATABASE_URL").unwrap(),
        "http://testserver",
    )
    .await
    .unwrap();
    let (transport, mut captured, server) =
        crate::push_provider::testing_transport(200, "{}", None).await;
    let mut sender = Sender {
        transport,
        ..Default::default()
    };
    let started = Instant::now();
    let watch = tokio::spawn(async move {
        while let Some((_, _, body)) = captured.recv().await {
            println!(
                "APNS {:.2} {}",
                started.elapsed().as_secs_f32(),
                String::from_utf8_lossy(&body)
            );
        }
    });
    if let Ok(ids) = env::var("LUMEN_TEST_PUSH_NOTICES") {
        for id in ids.split(',') {
            notify(&db, &mut sender, user, id.parse().unwrap())
                .await
                .ok()
                .unwrap();
            sender.settle().await;
        }
    } else {
        let passes = env::var("LUMEN_TEST_PUSH_PASSES").map_or(1, |v| v.parse().unwrap());
        for _ in 0..passes {
            sender.poll(&db).await.ok().unwrap();
        }
    }
    sender.settle().await;
    tokio::time::sleep(Duration::from_millis(200)).await;
    watch.abort();
    server.abort();
    db.close().await;
}

#[test]
fn a_click_on_an_update_notice_opens_the_updates_page() {
    // The server's notice names no source; its key says where it leads. A digest still opens the list.
    let notice = |key: &str, mode: &str| json!({"source_key":key,"origin":{},"push_mode":mode});
    assert_eq!(
        page(&notice("server-update:7", "push")),
        "/?app=settings&section=updates"
    );
    assert_eq!(
        page(&notice("server-update:7", "digest")),
        "/?app=notifications"
    );
    assert_eq!(page(&notice("inbox:7", "push")), "/?app=notifications");
}

#[test]
fn a_click_on_the_notice_of_a_run_of_a_chat_opens_that_chat() {
    let (task, chat) = (Uuid::from_u128(1), Uuid::from_u128(2));
    let run = |origin: Value| json!({"task_id":task,"origin":origin,"push_mode":"immediate"});
    // A job: her own window there. A question that stands there: its message.
    assert_eq!(
        page(&run(json!({"chat":chat}))),
        format!("/?app=chat&chat={chat}&message=lumen")
    );
    assert_eq!(
        page(&run(
            json!({"kind":"task","id":task,"chat":chat,"chat_message":7})
        )),
        format!("/?app=chat&chat={chat}&message=7")
    );
    assert_eq!(
        page(&run(json!({}))),
        format!("/?app=conversations&task={task}")
    );
}
