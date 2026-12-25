use super::*;
use serde_json::Value;

async fn waiting(pool: &PgPool, pid: i32) {
    tokio::time::timeout(Duration::from_secs(1), async {
        loop {
            let blocked: bool = sqlx::query_scalar(
                "SELECT coalesce(wait_event_type='Lock',false) FROM pg_stat_activity WHERE pid=$1",
            )
            .bind(pid)
            .fetch_one(pool)
            .await
            .unwrap();
            if blocked {
                break;
            }
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
    })
    .await
    .expect("expected real PostgreSQL lock wait");
}

fn headers(value: &Value) -> HeaderMap {
    let mut headers = HeaderMap::new();
    headers.insert("cookie", value["cookie"].as_str().unwrap().parse().unwrap());
    headers.insert(
        "x-lumen-csrf",
        value["csrf"].as_str().unwrap().parse().unwrap(),
    );
    headers.insert("origin", "http://testserver".parse().unwrap());
    headers
}

#[test]
fn rejects_ambiguous_cookie_and_headers() {
    assert_eq!(
        digest("abc"),
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    );
    for value in [
        "",
        "other=yes",
        "lumen_session=",
        "lumen_session=a; lumen_session=b",
        "lumen_session=a'b",
        "lumen_session=%61",
    ] {
        let mut h = HeaderMap::new();
        h.insert("cookie", value.parse().unwrap());
        assert_eq!(session_cookie(&h), Err(Error::Login));
    }
    let mut h = HeaderMap::new();
    h.append(
        "cookie",
        "other=x; lumen_session=abc_123-Z".parse().unwrap(),
    );
    assert_eq!(session_cookie(&h), Ok("abc_123-Z"));
    h.append("cookie", "lumen_session=other".parse().unwrap());
    assert_eq!(session_cookie(&h), Err(Error::Login));
    h.append("origin", "http://testserver".parse().unwrap());
    h.append("origin", "http://evil.invalid".parse().unwrap());
    assert_eq!(single_header(&h, "origin"), None);
    for (app, area) in [
        ("notes", "notes"),
        ("projects", "projects"),
        ("code", "code"),
        ("inbox", "inbox"),
        ("compose", "translate"),
        ("audio", "media"),
        ("vault", "vault_sync"),
    ] {
        assert_eq!(desktop_area(app), Some(area));
    }
    assert_eq!(desktop_area("unknown"), None);
}

async fn denied(db: &Database, h: &HeaderMap, method: Method, scope: Scope<'_>, expected: Error) {
    match db.begin(h, &method, scope).await {
        Err(error) => assert_eq!(error, expected),
        Ok(_) => panic!("unauthorized request accepted"),
    }
}

async fn visible(db: &Database, h: &HeaderMap, ids: &[Uuid]) -> Vec<Uuid> {
    let mut request = db
        .begin(h, &Method::GET, Scope::Area("notes"))
        .await
        .unwrap();
    let state = sqlx::query("SELECT current_user role,lumen_uid() actor,r.rolsuper,r.rolbypassrls FROM pg_roles r WHERE r.rolname=current_user")
        .fetch_one(request.connection()).await.unwrap();
    assert_eq!(state.get::<String, _>("role"), "lumen_app");
    assert_eq!(state.get::<Uuid, _>("actor"), request.session.id);
    assert!(!state.get::<bool, _>("rolsuper") && !state.get::<bool, _>("rolbypassrls"));
    let values = sqlx::query_scalar("SELECT id FROM documents WHERE id=ANY($1) ORDER BY id")
        .bind(ids)
        .fetch_all(request.connection())
        .await
        .unwrap();
    request.commit().await.unwrap();
    values
}

fn bearer(secret: &Value) -> HeaderMap {
    let mut headers = HeaderMap::new();
    headers.insert(
        "authorization",
        format!("Bearer {}", secret.as_str().unwrap())
            .parse()
            .unwrap(),
    );
    headers
}

/// Whether a transaction that began with this bearer (`begin_seat`) is the person's own, as its mark says.
async fn marked_bearer(db: &Database, h: &HeaderMap) -> bool {
    let mut request = db.begin_seat(h, "tasks").await.unwrap();
    let marked = request.person_key().await.unwrap();
    request.commit().await.unwrap();
    marked
}

/// The same for a session cookie (an app session of a desktop).
async fn marked_session(db: &Database, h: &HeaderMap) -> bool {
    let mut request = db.begin(h, &Method::GET, Scope::Profile).await.unwrap();
    let marked = request.person_key().await.unwrap();
    request.commit().await.unwrap();
    marked
}

async fn clean_pool(db: &Database, pid: i32) {
    let row = sqlx::query("SELECT pg_backend_pid() pid,current_user=session_user role,nullif(current_setting('lumen.user_id',true),'') IS NULL AND nullif(current_setting('lumen.seat',true),'') IS NULL clear,current_setting('application_name') name")
        .fetch_one(&db.pool).await.unwrap();
    assert_eq!(row.get::<i32, _>("pid"), pid);
    assert!(row.get::<bool, _>("role") && row.get::<bool, _>("clear"));
    assert_ne!(row.get::<String, _>("name"), "leaked");
}

#[tokio::test]
#[ignore = "requires Python-issued fixtures in an isolated PostgreSQL DB; tests/test_rust_access.py"]
async fn postgres_contract() {
    let fixture = std::env::var("LUMEN_RUST_TEST_FIXTURE").expect("isolated fixture required");
    let f: Value = serde_json::from_slice(&std::fs::read(fixture).unwrap()).unwrap();
    let db = Database::connect_with(
        f["url"].as_str().unwrap(),
        "http://testserver",
        1,
        Duration::from_secs(2),
    )
    .await
    .unwrap();
    let a = headers(&f["a"]);
    let b = headers(&f["b"]);
    let desktop = headers(&f["desktop"]);
    let mobile = headers(&f["mobile"]);
    let ids: Vec<Uuid> = f["documents"]
        .as_array()
        .unwrap()
        .iter()
        .map(|id| id.as_str().unwrap().parse().unwrap())
        .collect();
    let user_b: Uuid = f["b"]["id"].as_str().unwrap().parse().unwrap();
    let project: Uuid = f["project"].as_str().unwrap().parse().unwrap();
    let pid: i32 = sqlx::query_scalar("SELECT pg_backend_pid()")
        .fetch_one(&db.pool)
        .await
        .unwrap();
    // Cancellation between PostgreSQL accepting BEGIN and SQLx updating its depth counter.
    let mut interrupted = db.pool.acquire().await.unwrap();
    sqlx::query("BEGIN")
        .execute(&mut *interrupted)
        .await
        .unwrap();
    drop(interrupted);
    let recovered = db.pool.acquire().await.unwrap();
    let observer = PgPoolOptions::new()
        .max_connections(1)
        .connect(f["url"].as_str().unwrap())
        .await
        .unwrap();
    let idle: bool =
        sqlx::query_scalar("SELECT xact_start IS NULL FROM pg_stat_activity WHERE pid=$1")
            .bind(pid)
            .fetch_one(&observer)
            .await
            .unwrap();
    assert!(
        idle,
        "A returned connection retained an unacknowledged BEGIN"
    );
    drop(recovered);
    // A storage write must keep the browser's authorization until it commits.
    let proof = db.begin(&a, &Method::POST, Scope::Profile).await.unwrap();
    let actor = proof.session.id;
    let storage = db.storage_admin(proof).await.ok().unwrap();
    let blocked = sqlx::query("SELECT id FROM users WHERE id=$1 FOR UPDATE NOWAIT")
        .bind(actor)
        .execute(&observer)
        .await
        .expect_err("storage dropped its administrator lock");
    assert_eq!(
        blocked.as_database_error().unwrap().code().as_deref(),
        Some("55P03")
    );
    storage.rollback().await.unwrap();
    observer.close().await;
    let mut expected_a = vec![ids[0], ids[2]];
    expected_a.sort();
    let mut expected_b = vec![ids[1], ids[2]];
    expected_b.sort();
    for _ in 0..3 {
        assert_eq!(visible(&db, &a, &ids).await, expected_a);
        assert_eq!(visible(&db, &b, &ids).await, expected_b);
    }
    clean_pool(&db, pid).await;
    let mut reader = db
        .begin(&b, &Method::POST, Scope::Area("notes"))
        .await
        .unwrap();
    assert_eq!(
        sqlx::query("UPDATE documents SET title='forbidden' WHERE id=$1")
            .bind(ids[2])
            .execute(reader.connection())
            .await
            .unwrap()
            .rows_affected(),
        0
    );
    drop(reader);
    sqlx::query("DELETE FROM project_collection_members WHERE project_id=$1 AND user_id=$2")
        .bind(project)
        .bind(user_b)
        .execute(&db.pool)
        .await
        .unwrap();
    assert_eq!(visible(&db, &b, &ids).await, vec![ids[1]]);
    let concurrent = Database::connect_with(
        f["url"].as_str().unwrap(),
        "http://testserver",
        4,
        Duration::from_secs(2),
    )
    .await
    .unwrap();
    let mut reads = tokio::task::JoinSet::new();
    for index in 0..24 {
        let h = if index % 2 == 0 { a.clone() } else { b.clone() };
        let expected = if index % 2 == 0 {
            expected_a.clone()
        } else {
            vec![ids[1]]
        };
        let database = concurrent.clone();
        let documents = ids.clone();
        reads.spawn(async move {
            assert_eq!(visible(&database, &h, &documents).await, expected);
        });
    }
    while let Some(result) = reads.join_next().await {
        result.unwrap();
    }
    concurrent.close().await;

    let mut request = db
        .begin(&a, &Method::GET, Scope::Area("notes"))
        .await
        .unwrap();
    assert!(request.session.admin);
    sqlx::query("SET application_name='leaked'")
        .execute(request.connection())
        .await
        .unwrap();
    assert_eq!(
        sqlx::query("UPDATE documents SET title='foreign' WHERE id=$1")
            .bind(ids[1])
            .execute(request.connection())
            .await
            .unwrap()
            .rows_affected(),
        0
    );
    request.commit().await.unwrap();
    clean_pool(&db, pid).await;
    for sql in ["SELECT 1/0", "SELECT * FROM sessions"] {
        let mut request = db
            .begin(&a, &Method::GET, Scope::Area("notes"))
            .await
            .unwrap();
        sqlx::query("UPDATE documents SET title='must rollback' WHERE id=$1")
            .bind(ids[0])
            .execute(request.connection())
            .await
            .unwrap();
        assert!(
            sqlx::query(sql)
                .execute(request.connection())
                .await
                .is_err()
        );
        drop(request);
        clean_pool(&db, pid).await;
    }
    let mut request = db
        .begin(&a, &Method::POST, Scope::Area("notes"))
        .await
        .unwrap();
    assert!(sqlx::query("INSERT INTO documents(id,data_owner,author_id,kind,title,body) VALUES(gen_random_uuid(),ROW($1,NULL)::lumen_data_owner,$1,'note','forbidden','test')")
        .bind(user_b).execute(request.connection()).await.is_err());
    drop(request);
    clean_pool(&db, pid).await;
    let mut request = db.begin(&a, &Method::GET, Scope::Profile).await.unwrap();
    sqlx::query("SET LOCAL statement_timeout='30ms'")
        .execute(request.connection())
        .await
        .unwrap();
    assert!(
        sqlx::query("SELECT pg_sleep(1)")
            .execute(request.connection())
            .await
            .is_err()
    );
    drop(request);
    clean_pool(&db, pid).await;

    // Cancellation/panic after a write must roll back before the same socket is reused.
    for panic in [false, true] {
        let database = db.clone();
        let h = a.clone();
        let id = ids[0];
        let (sent, received) = tokio::sync::oneshot::channel();
        let task = tokio::spawn(async move {
            let mut request = database
                .begin(&h, &Method::POST, Scope::Area("notes"))
                .await
                .unwrap();
            sqlx::query("UPDATE documents SET title='must rollback' WHERE id=$1")
                .bind(id)
                .execute(request.connection())
                .await
                .unwrap();
            sent.send(()).unwrap();
            assert!(!panic, "synthetic panic");
            let _ = sqlx::query("SELECT pg_sleep(0.3)")
                .execute(request.connection())
                .await;
            std::future::pending::<()>().await;
        });
        received.await.unwrap();
        if !panic {
            tokio::time::sleep(Duration::from_millis(20)).await;
            task.abort();
        }
        let error = task.await.unwrap_err();
        assert!(if panic {
            error.is_panic()
        } else {
            error.is_cancelled()
        });
        clean_pool(&db, pid).await;
    }
    let title: String = sqlx::query_scalar("SELECT title FROM documents WHERE id=$1")
        .bind(ids[0])
        .fetch_one(&db.pool)
        .await
        .unwrap();
    assert_eq!(title, "Rust R04 fixture");

    // The mark of the person's own key lasts one transaction (review 01.12.2026, test 2). On this pool of one
    // connection each request below gets the very connection of the one before, and none may inherit its mark:
    // the key, then the device token; an app session issued with the key, then one issued without it, then the
    // token; a transaction that is dropped, not committed; and a refused one.
    let (key, token) = (bearer(&f["seat"]["key"]), bearer(&f["seat"]["token"]));
    let (seated_app, plain_app) = (
        headers(&f["seat"]["seated_app"]),
        headers(&f["seat"]["plain_app"]),
    );
    // Exercise the actual profile route on the same socket, alternating accounts and desktop keys.
    let mut router = crate::api::router(db.clone());
    for (session, role, admin) in [
        (&a, Some("admin"), true),
        (&b, Some("member"), false),
        (&seated_app, Some("member"), false),
        (&plain_app, None, false),
        (&mobile, Some("admin"), false),
        (&desktop, None, false),
        (&a, Some("admin"), true),
    ] {
        let mut request = axum::http::Request::get("/api/me")
            .body(axum::body::Body::empty())
            .unwrap();
        *request.headers_mut() = session.clone();
        let response = tower_service::Service::call(&mut router, request)
            .await
            .unwrap();
        assert_eq!(response.status(), 200);
        let body = axum::body::to_bytes(response.into_body(), 8192)
            .await
            .unwrap();
        let profile: Value = serde_json::from_slice(&body).unwrap();
        assert_eq!(
            profile["user"].get("account_role"),
            role.map(Value::from).as_ref()
        );
        assert_eq!(profile["user"]["admin"], admin);
        clean_pool(&db, pid).await;
    }
    for (expected, which) in [
        (true, "key"),
        (false, "token"),
        (false, "plain app session"),
        (true, "seated app session"),
        (false, "plain app session"),
        (true, "key"),
        (false, "token"),
        (true, "seated app session"),
        (false, "token"),
    ] {
        let marked = match which {
            "key" => marked_bearer(&db, &key).await,
            "token" => marked_bearer(&db, &token).await,
            "plain app session" => marked_session(&db, &plain_app).await,
            _ => marked_session(&db, &seated_app).await,
        };
        assert_eq!(marked, expected, "{which}");
        clean_pool(&db, pid).await;
    }
    let mut dropped = db.begin_seat(&key, "tasks").await.unwrap();
    assert!(dropped.person_key().await.unwrap());
    drop(dropped);
    assert!(!marked_bearer(&db, &token).await);
    clean_pool(&db, pid).await;
    let mut wrong = key.clone();
    wrong.insert("authorization", "Bearer not-a-key".parse().unwrap());
    assert_eq!(
        db.begin_seat(&wrong, "tasks").await.err(),
        Some(Error::RevokedDeviceToken)
    );
    assert!(marked_bearer(&db, &key).await);
    assert!(!marked_bearer(&db, &token).await);
    clean_pool(&db, pid).await;

    // A saturated one-connection pool fails within its configured acquisition bound.
    let held = db.begin(&a, &Method::GET, Scope::Profile).await.unwrap();
    let start = std::time::Instant::now();
    denied(&db, &b, Method::GET, Scope::Profile, Error::Database).await;
    assert!(start.elapsed() < Duration::from_secs(3));
    drop(held);
    clean_pool(&db, pid).await;

    let admin = PgPoolOptions::new()
        .max_connections(2)
        .connect(f["url"].as_str().unwrap())
        .await
        .unwrap();
    let hash_a = digest(session_cookie(&a).unwrap());
    // Expiry while waiting for a row lock must not authorize the earlier snapshot.
    sqlx::query("UPDATE sessions SET expires=clock_timestamp()+interval '500 milliseconds' WHERE token_hash=$1")
        .bind(&hash_a).execute(&admin).await.unwrap();
    let mut blocker = admin.begin().await.unwrap();
    sqlx::query("SELECT 1 FROM sessions WHERE token_hash=$1 FOR UPDATE")
        .bind(&hash_a)
        .execute(&mut *blocker)
        .await
        .unwrap();
    let database = db.clone();
    let h = a.clone();
    let pending =
        tokio::spawn(async move { database.begin(&h, &Method::GET, Scope::Profile).await.err() });
    waiting(&admin, pid).await;
    tokio::time::sleep(Duration::from_millis(550)).await;
    blocker.commit().await.unwrap();
    assert_eq!(pending.await.unwrap(), Some(Error::Login));
    sqlx::query("UPDATE sessions SET expires=now()+interval '1 day' WHERE token_hash=$1")
        .bind(&hash_a)
        .execute(&admin)
        .await
        .unwrap();
    clean_pool(&db, pid).await;
    // Cancellation during authentication returns no identity and clears its locks.
    let mut blocker = admin.begin().await.unwrap();
    sqlx::query("SELECT 1 FROM sessions WHERE token_hash=$1 FOR UPDATE")
        .bind(&hash_a)
        .execute(&mut *blocker)
        .await
        .unwrap();
    let database = db.clone();
    let h = a.clone();
    let pending =
        tokio::spawn(async move { database.begin(&h, &Method::GET, Scope::Profile).await.err() });
    waiting(&admin, pid).await;
    pending.abort();
    assert!(pending.await.unwrap_err().is_cancelled());
    blocker.rollback().await.unwrap();
    clean_pool(&db, pid).await;

    for (header, value, expected) in [
        ("origin", "http://evil.invalid", Error::Origin),
        ("x-lumen-csrf", "wrong", Error::Csrf),
        ("cookie", "lumen_session=invalid", Error::Login),
    ] {
        let mut h = a.clone();
        h.insert(header, value.parse().unwrap());
        denied(&db, &h, Method::POST, Scope::Area("notes"), expected).await;
    }
    for (name, error) in [
        ("origin", Error::Origin),
        ("x-lumen-csrf", Error::Csrf),
        ("cookie", Error::Login),
    ] {
        let mut h = a.clone();
        h.remove(name);
        denied(&db, &h, Method::POST, Scope::Profile, error).await;
    }
    denied(&db, &a, Method::GET, Scope::Area("unknown"), Error::Scope).await;
    let mut request = db
        .begin(&a, &Method::POST, Scope::Area("notes"))
        .await
        .unwrap();
    assert!(
        sqlx::query("SELECT * FROM sessions")
            .execute(request.connection())
            .await
            .is_err()
    );
    drop(request);
    for h in [&desktop, &mobile] {
        let request = db
            .begin(h, &Method::GET, Scope::Area("notes"))
            .await
            .unwrap();
        assert!(!request.session.admin);
        assert_ne!(request.session.device, Device::Browser);
        drop(request);
    }
    denied(
        &db,
        &desktop,
        Method::GET,
        Scope::Area("drive"),
        Error::Scope,
    )
    .await;
    // Desktop grants remain bound to their origin, app and account.
    let desktop_id: Uuid = f["desktop"]["id"].as_str().unwrap().parse().unwrap();
    for (change, restore) in [
        (
            "UPDATE desktop_app_logins SET origin='http://evil.invalid' WHERE user_id=$1",
            "UPDATE desktop_app_logins SET origin='http://testserver' WHERE user_id=$1",
        ),
        (
            "UPDATE desktop_app_logins SET app='projects' WHERE user_id=$1",
            "UPDATE desktop_app_logins SET app='notes' WHERE user_id=$1",
        ),
    ] {
        sqlx::query(change)
            .bind(desktop_id)
            .execute(&admin)
            .await
            .unwrap();
        denied(&db, &desktop, Method::GET, Scope::Profile, Error::Desktop).await;
        sqlx::query(restore)
            .bind(desktop_id)
            .execute(&admin)
            .await
            .unwrap();
    }
    // Desktop revision changes invalidate app sessions even if a capability returns.
    sqlx::query("UPDATE devices SET permissions_revision=permissions_revision+1 WHERE user_id=$1")
        .bind(desktop_id)
        .execute(&db.pool)
        .await
        .unwrap();
    denied(&db, &desktop, Method::GET, Scope::Profile, Error::Desktop).await;
    let mobile_id: Uuid = f["mobile"]["id"].as_str().unwrap().parse().unwrap();
    sqlx::query("UPDATE devices SET capabilities=ARRAY['notes'] WHERE user_id=$1")
        .bind(mobile_id)
        .execute(&db.pool)
        .await
        .unwrap();
    denied(
        &db,
        &mobile,
        Method::GET,
        Scope::Area("drive"),
        Error::Scope,
    )
    .await;
    let mobile_device: Uuid = sqlx::query_scalar("SELECT id FROM devices WHERE user_id=$1")
        .bind(mobile_id)
        .fetch_one(&admin)
        .await
        .unwrap();
    sqlx::query("UPDATE devices SET user_id=$1 WHERE id=$2")
        .bind(user_b)
        .bind(mobile_device)
        .execute(&admin)
        .await
        .unwrap();
    denied(&db, &mobile, Method::GET, Scope::Profile, Error::Login).await;
    sqlx::query("UPDATE devices SET user_id=$1 WHERE id=$2")
        .bind(mobile_id)
        .bind(mobile_device)
        .execute(&admin)
        .await
        .unwrap();
    // Revocation waits for an authorized transaction, then denies the next request.
    let held = db
        .begin(&mobile, &Method::GET, Scope::Area("notes"))
        .await
        .unwrap();
    let mut revoker = admin.acquire().await.unwrap();
    let revoker_pid: i32 = sqlx::query_scalar("SELECT pg_backend_pid()")
        .fetch_one(&mut *revoker)
        .await
        .unwrap();
    let revoke = tokio::spawn(async move {
        sqlx::query("UPDATE devices SET revoked=true WHERE id=$1")
            .bind(mobile_device)
            .execute(&mut *revoker)
            .await
    });
    waiting(&admin, revoker_pid).await;
    drop(held);
    assert_eq!(revoke.await.unwrap().unwrap().rows_affected(), 1);
    denied(&db, &mobile, Method::GET, Scope::Profile, Error::Login).await;

    // Native authentication holds the same revocation and pool-cleanup fences.
    let mut native = HeaderMap::new();
    native.insert(
        "authorization",
        format!("Bearer {}", f["native"]["token"].as_str().unwrap())
            .parse()
            .unwrap(),
    );
    let native_id: Uuid = f["native"]["id"].as_str().unwrap().parse().unwrap();
    let mut held = db.begin_device(&native, "drive").await.unwrap();
    assert!(!held.session.admin);
    assert_eq!(held.session.device, Device::Paired(native_id));
    assert_eq!(held.backup_usage().await.unwrap(), (0, false));
    let state = sqlx::query("SELECT current_user role,lumen_uid() actor")
        .fetch_one(held.connection())
        .await
        .unwrap();
    assert_eq!(state.get::<String, _>("role"), "lumen_app");
    assert_eq!(state.get::<Uuid, _>("actor"), held.session.id);
    let actual: Vec<Uuid> =
        sqlx::query_scalar("SELECT id FROM documents WHERE id=ANY($1) ORDER BY id")
            .bind(&ids)
            .fetch_all(held.connection())
            .await
            .unwrap();
    assert_eq!(actual, expected_a);
    let mut revoker = admin.acquire().await.unwrap();
    let revoker_pid: i32 = sqlx::query_scalar("SELECT pg_backend_pid()")
        .fetch_one(&mut *revoker)
        .await
        .unwrap();
    let revoke = tokio::spawn(async move {
        sqlx::query("UPDATE devices SET capabilities='{}' WHERE id=$1")
            .bind(native_id)
            .execute(&mut *revoker)
            .await
    });
    waiting(&admin, revoker_pid).await;
    held.commit().await.unwrap();
    assert_eq!(revoke.await.unwrap().unwrap().rows_affected(), 1);
    assert!(matches!(
        db.begin_device(&native, "drive").await,
        Err(Error::DeviceCapability)
    ));
    clean_pool(&db, pid).await;
    sqlx::query("UPDATE devices SET capabilities=ARRAY['drive'] WHERE id=$1")
        .bind(native_id)
        .execute(&admin)
        .await
        .unwrap();
    let mut failed = db.begin_device(&native, "drive").await.unwrap();
    assert!(
        sqlx::query("SELECT 1/0")
            .execute(failed.connection())
            .await
            .is_err()
    );
    drop(failed);
    clean_pool(&db, pid).await;
    let cancel_db = db.clone();
    let cancel_headers = native.clone();
    let (ready, received) = tokio::sync::oneshot::channel();
    let pending = tokio::spawn(async move {
        let _request = cancel_db
            .begin_device(&cancel_headers, "drive")
            .await
            .unwrap();
        ready.send(()).unwrap();
        std::future::pending::<()>().await;
    });
    received.await.unwrap();
    pending.abort();
    assert!(pending.await.unwrap_err().is_cancelled());
    clean_pool(&db, pid).await;

    // Another valid session cannot keep a revoked/expired token alive.
    let hash_b = digest(session_cookie(&b).unwrap());
    sqlx::query("UPDATE sessions SET expires=now()-interval '1 second' WHERE token_hash=$1")
        .bind(&hash_b)
        .execute(&db.pool)
        .await
        .unwrap();
    denied(&db, &b, Method::GET, Scope::Profile, Error::Login).await;
    sqlx::query("DELETE FROM sessions WHERE token_hash=$1")
        .bind(&hash_b)
        .execute(&db.pool)
        .await
        .unwrap();
    denied(&db, &b, Method::GET, Scope::Profile, Error::Login).await;
    let user_a: Uuid = f["a"]["id"].as_str().unwrap().parse().unwrap();
    sqlx::query("UPDATE users SET active=false WHERE id=$1")
        .bind(user_a)
        .execute(&db.pool)
        .await
        .unwrap();
    denied(&db, &a, Method::GET, Scope::Profile, Error::Login).await;
    assert!(matches!(
        db.begin_device(&native, "drive").await,
        Err(Error::RevokedDeviceToken)
    ));
    clean_pool(&db, pid).await;
    admin.close().await;
    db.close().await;
}

/// No schema and no database handle: the steps' locks stand on their own connection (`Steps`).
#[tokio::test]
async fn one_connection_holds_every_step_of_a_process() {
    let Ok(url) = std::env::var("LUMEN_TEST_DATABASE_URL") else {
        eprintln!("LUMEN_TEST_DATABASE_URL is not set: skipped");
        return;
    };
    let (mine, other) = (worker::Steps::new(&url), worker::Steps::new(&url));
    let seen = PgPool::connect(&url).await.unwrap();
    // A lock is freed a moment after it is dropped.
    async fn soon_free(steps: &std::sync::Arc<tokio::sync::Mutex<worker::Steps>>, act: Uuid) {
        tokio::time::timeout(Duration::from_secs(5), async {
            while StepLock::take(steps, act).await.unwrap().is_none() {
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
        })
        .await
        .expect("the lock was left held");
    }

    let acts: Vec<Uuid> = (0..40).map(|_| Uuid::new_v4()).collect();
    let mut asked = tokio::task::JoinSet::new();
    for act in acts.clone() {
        let steps = mine.clone();
        asked.spawn(async move {
            (
                act,
                StepLock::take(&steps, act).await.unwrap().expect("free"),
            )
        });
    }
    let mut running = std::collections::HashMap::new();
    while let Some(one) = asked.join_next().await {
        let (act, lock) = one.unwrap();
        running.insert(act, lock);
    }
    let first: Vec<i32> = sqlx::query_scalar("SELECT pid FROM pg_stat_activity WHERE datname=current_database() AND application_name='lumen-step'")
        .fetch_all(&seen)
        .await
        .unwrap();
    assert_eq!(first.len(), 1, "40 steps at once need one connection");

    // Held: in the same process (where `acts::tidy` asks too) although one session gets its own lock again, and in another.
    assert!(StepLock::take(&mine, acts[0]).await.unwrap().is_none());
    assert!(StepLock::take(&other, acts[0]).await.unwrap().is_none());

    // The connection breaks: the next step brings a new one, which holds the running ones again.
    sqlx::query("SELECT pg_terminate_backend($1,5000)")
        .bind(first[0])
        .execute(&seen)
        .await
        .unwrap();
    let late = Uuid::new_v4();
    let _late = StepLock::take(&mine, late).await.unwrap().expect("free");
    for act in [acts[0], acts[39], late] {
        assert!(StepLock::take(&other, act).await.unwrap().is_none());
    }

    // The database may still hold a lock for the broken connection when the new one asks: it asks again.
    sqlx::query("SELECT pg_terminate_backend(pid,5000) FROM pg_stat_activity WHERE datname=current_database() AND application_name='lumen-step' AND pid IN (SELECT pid FROM pg_locks WHERE locktype='advisory' GROUP BY pid HAVING count(*)>1)")
        .execute(&seen)
        .await
        .unwrap();
    let mut lingering = seen.acquire().await.unwrap();
    sqlx::query("SELECT pg_advisory_lock(hashtextextended('act:'||$1::text,0))")
        .bind(acts[0])
        .execute(&mut *lingering)
        .await
        .unwrap();
    let gone = tokio::spawn(async move {
        tokio::time::sleep(Duration::from_millis(300)).await;
        sqlx::query("SELECT pg_advisory_unlock_all()")
            .execute(&mut *lingering)
            .await
            .unwrap();
    });
    let _later = StepLock::take(&mine, Uuid::new_v4())
        .await
        .unwrap()
        .expect("free");
    gone.await.unwrap();
    assert!(StepLock::take(&other, acts[0]).await.unwrap().is_none());

    // A step that nobody holds any more is found, by another process and by this one.
    running.remove(&acts[0]);
    soon_free(&other, acts[0]).await;
    soon_free(&mine, acts[0]).await;
    assert!(StepLock::take(&other, acts[1]).await.unwrap().is_none());

    // Given up while it is being asked for: nothing stays held.
    let dropped = Uuid::new_v4();
    tokio::select! {
        biased;
        _ = StepLock::take(&mine, dropped) => panic!("answered before it could be given up"),
        () = std::future::ready(()) => {}
    }
    soon_free(&mine, dropped).await;
    soon_free(&other, dropped).await;
}
