use super::*;
use std::{env, sync::Arc};

#[tokio::test]
#[ignore = "Requires the existing isolated PostgreSQL runner and synthetic push fixture"]
async fn database_delivery_contract() {
    let user: Uuid = env::var("LUMEN_TEST_PUSH_USER").unwrap().parse().unwrap();
    let device: Uuid = env::var("LUMEN_TEST_PUSH_DEVICE").unwrap().parse().unwrap();
    let id: i64 = env::var("LUMEN_TEST_PUSH_NOTICE").unwrap().parse().unwrap();
    let case = env::var("LUMEN_TEST_PUSH_CASE").unwrap();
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
    let (mut transport, mut captured, server) = crate::push_provider::testing_transport(
        status,
        "{}",
        matches!(
            case.as_str(),
            "new_revision" | "digest_new_revision" | "cancelled"
        )
        .then(|| gate.clone()),
    )
    .await;
    if case == "cancelled" {
        {
            let sending = notify(&db, &mut transport, user, id);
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
            notify(&db, &mut transport, user, id),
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
    if matches!(case.as_str(), "new_revision" | "digest_new_revision") {
        let sending = notify(&db, &mut transport, user, id);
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
        notify(&db, &mut transport, user, id).await.ok().unwrap();
        let sent = matches!(
            case.as_str(),
            "accepted" | "digest" | "invalid" | "deferred" | "old_reminder"
        );
        if sent {
            let (headers, _, body) = captured.try_recv().unwrap();
            let payload: Value = serde_json::from_slice(&body).unwrap();
            assert_eq!(payload["lumen_notification_id"], id.to_string());
            assert_eq!(payload["aps"]["sound"], "default");
            assert!(!String::from_utf8(body).unwrap().contains("Private"));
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
    notify(&db, &mut transport, user, id).await.ok().unwrap();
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
