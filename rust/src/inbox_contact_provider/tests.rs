use super::*;

#[tokio::test]
#[ignore = "Uses the isolated database and verified TLS peer in test_rust_contact_provider.py"]
async fn contact_provider_contract() {
    let _ = rustls::crypto::ring::default_provider().install_default();
    let fixture: Value = serde_json::from_slice(
        &std::fs::read(std::env::var("LUMEN_RUST_TEST_FIXTURE").unwrap()).unwrap(),
    )
    .unwrap();
    let url = reqwest::Url::parse(fixture["url"].as_str().unwrap()).unwrap();
    assert_eq!(url.host_str(), Some("127.0.0.1"));
    assert!(crate::access::isolated_test_port(url.port()));
    let suffix = url
        .path()
        .strip_prefix("/lumen_acceptance_test_")
        .filter(|s| s.len() == 12)
        .or_else(|| {
            url.path()
                .strip_prefix("/lumen_case_")
                .filter(|s| s.len() == 32)
        })
        .unwrap();
    assert!(suffix.bytes().all(|c| c.is_ascii_hexdigit()));
    let db = Database::connect(url.as_str(), "http://testserver")
        .await
        .unwrap_or_else(|_| panic!("Contract operation rejected"));
    let headers: HeaderMap = fixture["headers"]
        .as_object()
        .unwrap()
        .iter()
        .map(|(key, value)| {
            (
                axum::http::HeaderName::from_bytes(key.as_bytes()).unwrap(),
                value.as_str().unwrap().parse().unwrap(),
            )
        })
        .collect();
    let other: HeaderMap = fixture["other_headers"]
        .as_object()
        .unwrap()
        .iter()
        .map(|(key, value)| {
            (
                axum::http::HeaderName::from_bytes(key.as_bytes()).unwrap(),
                value.as_str().unwrap().parse().unwrap(),
            )
        })
        .collect();
    let id = Uuid::parse_str(fixture["account"].as_str().unwrap()).unwrap();
    let mut tx = crate::inbox_preferences::begin(&db, &headers, &Method::POST)
        .await
        .unwrap_or_else(|_| panic!("Contract operation rejected"));
    let account = account(&mut tx, id)
        .await
        .unwrap_or_else(|_| panic!("Contract operation rejected"));
    let original = source_state(&mut tx, id, true)
        .await
        .unwrap_or_else(|_| panic!("Contract operation rejected"))
        .unwrap();
    let mail: String =
        sqlx::query_scalar("SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=$1")
            .bind(id)
            .fetch_one(tx.connection())
            .await
            .unwrap_or_else(|_| panic!("Contract operation rejected"));
    let cfg = service_config::decrypt(original["config_cipher"].as_str().unwrap())
        .unwrap_or_else(|_| panic!("Test cipher rejected"));
    for (key, value) in [
        ("purpose", json!("mail")),
        ("subject", json!("foreign")),
        ("client_id", json!("foreign")),
        ("account_id", json!(Uuid::new_v4())),
        ("user_id", json!(Uuid::new_v4())),
    ] {
        let mut invalid_cfg = cfg.clone();
        invalid_cfg[key] = value;
        let mut source = original.clone();
        source["config_cipher"] = json!(
            service_config::encrypt(&invalid_cfg)
                .unwrap_or_else(|_| panic!("Test cipher rejected"))
        );
        assert!(
            token_with(&mut tx, &source, &account, async |_, _, _, _, _| panic!(
                "Invalid binding attempted refresh"
            ))
            .await
            .is_err()
        );
    }
    let mut expired = cfg.clone();
    expired["expires_at"] = json!(0);
    let mut source = original.clone();
    source["config_cipher"] =
        json!(service_config::encrypt(&expired).unwrap_or_else(|_| panic!("Test cipher rejected")));
    let refreshed=token_with(&mut tx,&source,&account,async |old,_,_,_,scope| {
        assert!(old["refresh_token"]=="synthetic-refresh");
        assert_eq!(scope,"openid email https://www.googleapis.com/auth/contacts.readonly");
        Ok(json!({"access_token":"contacts-refreshed","refresh_token":"contacts-rotated","expires_at":jiff::Timestamp::now().as_second()+3600}))
    }).await.unwrap_or_else(|_|panic!("Contact refresh rejected"));
    assert!(refreshed == "contacts-refreshed");
    let saved: String =
        sqlx::query_scalar("SELECT config_cipher FROM inbox_contact_sources WHERE account_id=$1")
            .bind(id)
            .fetch_one(tx.connection())
            .await
            .unwrap_or_else(|_| panic!("Contract operation rejected"));
    assert!(
        service_config::decrypt(&saved).unwrap_or_else(|_| panic!("Test cipher rejected"))["access_token"]
            == "contacts-refreshed"
    );
    let current_mail: String =
        sqlx::query_scalar("SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=$1")
            .bind(id)
            .fetch_one(tx.connection())
            .await
            .unwrap_or_else(|_| panic!("Contract operation rejected"));
    assert!(mail == current_mail);
    sqlx::query("UPDATE inbox_contact_sources SET config_cipher=$1 WHERE account_id=$2")
        .bind(original["config_cipher"].as_str().unwrap())
        .bind(id)
        .execute(tx.connection())
        .await
        .unwrap_or_else(|_| panic!("Contract operation rejected"));
    tx.commit()
        .await
        .unwrap_or_else(|_| panic!("Contract operation rejected"));
    for case in fixture["fields"].as_array().unwrap() {
        assert_eq!(
            serde_json::to_value(people(id, case["input"].as_array().unwrap())).unwrap(),
            case["expected"]
        );
    }
    let base = reqwest::Url::parse(fixture["base"].as_str().unwrap()).unwrap();
    assert_eq!(base.scheme(), "https");
    assert!(base.host_str().unwrap().parse::<std::net::IpAddr>().is_ok());
    let client = Client {
        url: base.clone(),
        http: reqwest::Client::builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .retry(reqwest::retry::never())
            .timeout(Duration::from_secs(5))
            .build()
            .unwrap(),
    };
    let (one, two) = tokio::join!(
        sync_with(&db, &headers, id, 1, Some(&client)),
        sync_with(&db, &headers, id, 1, Some(&client))
    );
    assert_ne!(one.is_ok(), two.is_ok());
    let first = one
        .or(two)
        .unwrap_or_else(|_| panic!("First contact page rejected"));
    assert_eq!(first["pending"], true);
    assert_eq!(first["scanned"], 1);
    let mut tx = crate::inbox_preferences::begin(&db, &headers, &Method::GET)
        .await
        .unwrap_or_else(|_| panic!("Contract operation rejected"));
    let partial = source_state(&mut tx, id, false)
        .await
        .unwrap_or_else(|_| panic!("Contract operation rejected"))
        .unwrap();
    assert!(partial["complete_id"].is_null());
    tx.commit()
        .await
        .unwrap_or_else(|_| panic!("Contract operation rejected"));
    let second = sync_with(&db, &headers, id, 2, Some(&client))
        .await
        .unwrap_or_else(|_| panic!("Second contact page rejected"));
    assert_eq!(second["pending"], false);
    assert_eq!(second["scanned"], 2);
    let mut tx = crate::inbox_preferences::begin(&db, &headers, &Method::GET)
        .await
        .unwrap_or_else(|_| panic!("Contract operation rejected"));
    let completed = source_state(&mut tx, id, false)
        .await
        .unwrap_or_else(|_| panic!("Contract operation rejected"))
        .unwrap();
    tx.commit()
        .await
        .unwrap_or_else(|_| panic!("Contract operation rejected"));
    let mut tx = crate::inbox_preferences::begin(&db, &headers, &Method::POST)
        .await
        .unwrap_or_else(|_| panic!("Contact scope rejected"));
    sqlx::query("UPDATE inbox_contact_sources SET pages=99,scanned=9900,page_token='limit-cursor' WHERE account_id=$1").bind(id).execute(tx.connection()).await.unwrap();
    tx.commit().await.unwrap();
    let mut url = base.clone();
    url.query_pairs_mut().append_pair("fault", "limit");
    let limited = Client {
        url,
        http: client.http.clone(),
    };
    let limit = sync_with(&db, &headers, id, 3, Some(&limited))
        .await
        .err()
        .unwrap();
    assert_eq!(limit.0, StatusCode::PAYLOAD_TOO_LARGE);
    let mut tx = crate::inbox_preferences::begin(&db, &headers, &Method::POST)
        .await
        .unwrap_or_else(|_| panic!("Contact scope rejected"));
    let state = source_state(&mut tx, id, false)
        .await
        .unwrap_or_else(|_| panic!("Contact source rejected"))
        .unwrap();
    assert_eq!(state["complete_id"], completed["complete_id"]);
    assert_eq!(state["revision"], 3);
    sqlx::query(
        "UPDATE inbox_contact_sources SET pages=2,scanned=2,page_token=NULL WHERE account_id=$1",
    )
    .bind(id)
    .execute(tx.connection())
    .await
    .unwrap();
    tx.commit().await.unwrap();
    let pending = sync_with(&db, &headers, id, 3, Some(&client))
        .await
        .unwrap_or_else(|_| panic!("Replacement contact page rejected"));
    assert_eq!(pending["pending"], true);
    for fault in [
        "redirect",
        "auth",
        "malformed",
        "oversized",
        "loop",
        "invalid-token",
    ] {
        let mut url = base.clone();
        url.query_pairs_mut().append_pair("fault", fault);
        let broken = Client {
            url,
            http: client.http.clone(),
        };
        assert!(
            broken
                .page("synthetic-access", Some("repeat"))
                .await
                .is_err(),
            "Provider boundary accepted {fault}"
        );
    }
    let mut url = base.clone();
    url.query_pairs_mut().append_pair("fault", "auth");
    let broken = Client {
        url,
        http: client.http.clone(),
    };
    assert!(
        sync_with(&db, &headers, id, 4, Some(&broken))
            .await
            .is_err()
    );
    let mut tx = crate::inbox_preferences::begin(&db, &headers, &Method::GET)
        .await
        .unwrap_or_else(|_| panic!("Contract operation rejected"));
    let still = source_state(&mut tx, id, false)
        .await
        .unwrap_or_else(|_| panic!("Contract operation rejected"))
        .unwrap();
    assert_eq!(still["revision"], 4);
    assert_eq!(still["complete_id"], completed["complete_id"]);
    tx.commit()
        .await
        .unwrap_or_else(|_| panic!("Contract operation rejected"));
    let done = sync_with(&db, &headers, id, 4, Some(&client))
        .await
        .unwrap_or_else(|_| panic!("Replacement completion rejected"));
    assert_eq!(done["scanned"], 1);
    assert_eq!(done["pending"], false);
    let mut tx = crate::inbox_preferences::begin(&db, &headers, &Method::GET)
        .await
        .unwrap_or_else(|_| panic!("Contract operation rejected"));
    let names: Vec<String> = sqlx::query_scalar(
        "SELECT payload->>'name' FROM inbox_provider_contacts WHERE account_id=$1",
    )
    .bind(id)
    .fetch_all(tx.connection())
    .await
    .unwrap_or_else(|_| panic!("Contract operation rejected"));
    assert_eq!(names, vec!["Changed Bob"]);
    let snapshot = source_state(&mut tx, id, false)
        .await
        .unwrap_or_else(|_| panic!("Contract operation rejected"))
        .unwrap();
    let untouched: String =
        sqlx::query_scalar("SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=$1")
            .bind(id)
            .fetch_one(tx.connection())
            .await
            .unwrap_or_else(|_| panic!("Contract operation rejected"));
    assert!(untouched == mail);
    tx.commit()
        .await
        .unwrap_or_else(|_| panic!("Contract operation rejected"));
    assert!(sync_with(&db, &other, id, 5, Some(&client)).await.is_err());
    let mut url = base;
    url.query_pairs_mut().append_pair("fault", "change-account");
    let changed = Client {
        url,
        http: client.http.clone(),
    };
    assert!(
        sync_with(&db, &headers, id, 5, Some(&changed))
            .await
            .is_err()
    );
    let mut tx = crate::inbox_preferences::begin(&db, &headers, &Method::GET)
        .await
        .unwrap_or_else(|_| panic!("Contract operation rejected"));
    let after = source_state(&mut tx, id, false)
        .await
        .unwrap_or_else(|_| panic!("Contract operation rejected"))
        .unwrap();
    assert_eq!(after["complete_id"], snapshot["complete_id"]);
    assert_eq!(after["revision"], snapshot["revision"]);
    tx.commit()
        .await
        .unwrap_or_else(|_| panic!("Contract operation rejected"));
    let mut url = client.url.clone();
    url.query_pairs_mut().append_pair("fault", "bulk");
    let bulk = Client {
        url,
        http: client.http.clone(),
    };
    let start = std::time::Instant::now();
    let result = sync_with(&db, &headers, id, 5, Some(&bulk))
        .await
        .unwrap_or_else(|_| panic!("Bulk contact page rejected"));
    assert_eq!(result["scanned"], 100);
    assert!(start.elapsed() < Duration::from_secs(2));
    let mut tx = crate::inbox_preferences::begin(&db, &headers, &Method::GET)
        .await
        .unwrap_or_else(|_| panic!("Contact scope rejected"));
    let count: i64 =
        sqlx::query_scalar("SELECT count(*) FROM inbox_provider_contacts WHERE account_id=$1")
            .bind(id)
            .fetch_one(tx.connection())
            .await
            .unwrap();
    assert_eq!(count, 1000);
    tx.commit().await.unwrap();
}
