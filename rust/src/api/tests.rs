//! The access contract through the real routes, on the fixtures of `tests/test_rust_access.py`.
use axum::http::HeaderMap;
use serde_json::Value;
use sqlx::Row;

use crate::access::Database;

/// The one socket of the pool carries nothing of the request before.
async fn clean_pool(db: &Database, pid: i32) {
    let row = sqlx::query("SELECT pg_backend_pid() pid,current_user=session_user role,nullif(current_setting('lumen.user_id',true),'') IS NULL AND nullif(current_setting('lumen.seat',true),'') IS NULL clear,current_setting('application_name') name")
        .fetch_one(db.contract_pool()).await.unwrap();
    assert_eq!(row.get::<i32, _>("pid"), pid);
    assert!(row.get::<bool, _>("role") && row.get::<bool, _>("clear"));
    assert_ne!(row.get::<String, _>("name"), "leaked");
}

/// The profile route on one socket, alternating accounts and desktop keys.
#[tokio::test]
#[ignore = "requires Python-issued fixtures in an isolated PostgreSQL DB; tests/test_rust_access.py"]
async fn postgres_contract_routes() {
    let fixture = std::env::var("LUMEN_RUST_TEST_FIXTURE").expect("isolated fixture required");
    let f: Value = serde_json::from_slice(&std::fs::read(fixture).unwrap()).unwrap();
    let url = f["url"].as_str().unwrap();
    let db = Database::contract_connect(url, "http://testserver")
        .await
        .unwrap();
    let pid: i32 = sqlx::query_scalar("SELECT pg_backend_pid()")
        .fetch_one(db.contract_pool())
        .await
        .unwrap();
    let headers = |value: &Value| {
        let mut headers = HeaderMap::new();
        headers.insert("cookie", value["cookie"].as_str().unwrap().parse().unwrap());
        let csrf = value["csrf"].as_str().unwrap().parse().unwrap();
        headers.insert("x-lumen-csrf", csrf);
        headers.insert("origin", "http://testserver".parse().unwrap());
        headers
    };
    let (a, b) = (headers(&f["a"]), headers(&f["b"]));
    let (desktop, mobile) = (headers(&f["desktop"]), headers(&f["mobile"]));
    let seated_app = headers(&f["seat"]["seated_app"]);
    let plain_app = headers(&f["seat"]["plain_app"]);
    let mut router = super::router(db.clone());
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
    db.close().await;
}
