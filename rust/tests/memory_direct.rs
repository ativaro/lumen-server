//! Exercise the worker dispatcher and the browser routes without a model; the routes are those of the started program.
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    io::Write,
    net::TcpListener,
    process::{Child, Command, Stdio},
    time::{Duration, Instant},
};
use uuid::Uuid;

/// The API of the program on a free port.
struct Api(Child, String, #[allow(dead_code)] tempfile::TempDir);
impl Drop for Api {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

async fn api(url: &str) -> Api {
    let _ = rustls::crypto::ring::default_provider().install_default();
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let address = listener.local_addr().unwrap().to_string();
    drop(listener);
    let data = tempfile::tempdir().unwrap();
    let child = Command::new(env!("CARGO_BIN_EXE_lumen-backend"))
        .arg("api")
        .env("LUMEN_RUST_LISTEN", &address)
        .env("LUMEN_DATABASE_URL", url)
        .env("LUMEN_ORIGIN", "http://testserver")
        .env(
            "LUMEN_SECRET_KEY",
            "synthetic-memory-secret-key-of-32-characters",
        )
        .env("LUMEN_DATA", data.path())
        .stdout(Stdio::null())
        .spawn()
        .unwrap();
    let mut api = Api(child, address, data);
    let ready = format!("http://{}/readyz", api.1);
    let deadline = Instant::now() + Duration::from_secs(60);
    while !reqwest::get(&ready).await.is_ok_and(|r| r.status() == 204) {
        assert!(
            api.0.try_wait().unwrap().is_none() && Instant::now() < deadline,
            "API not ready"
        );
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    api
}

fn tool(url: &str, task: Uuid, name: &str, args: Value) -> Value {
    let mut child = Command::new(env!("CARGO_BIN_EXE_lumen-backend"))
        .arg("tool-dispatch")
        .env("LUMEN_DATABASE_URL", url)
        .env("LUMEN_ORIGIN", "http://testserver")
        .env("LUMEN_TEST_WHOLE_RESULTS", "1")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let input = json!({"task":task,"operation":"execute","call":Uuid::new_v4(),"name":name,"arguments":args});
    child
        .stdin
        .take()
        .unwrap()
        .write_all(input.to_string().as_bytes())
        .unwrap();
    let out = child.wait_with_output().unwrap();
    assert!(out.status.success());
    let reply: Value = serde_json::from_slice(&out.stdout).unwrap();
    reply.get("result").cloned().unwrap_or(reply)
}

async fn browser(api: &Api, token: &str, method: &str, path: &str, body: &str) -> Value {
    let response = reqwest::Client::new()
        .request(
            method.parse().unwrap(),
            format!("http://{}/api/{path}", api.1),
        )
        .header("cookie", format!("lumen_session={token}"))
        .header("origin", "http://testserver")
        .header("x-lumen-csrf", token)
        .header("content-type", "application/json")
        .body(body.to_owned())
        .send()
        .await
        .unwrap();
    let status = response.status();
    let bytes = response.bytes().await.unwrap();
    assert!(status.is_success(), "{path}: {status} {bytes:?}");
    if bytes.is_empty() {
        Value::Null
    } else {
        serde_json::from_slice(&bytes).unwrap()
    }
}

async fn running(pool: &sqlx::PgPool) -> (Uuid, Uuid) {
    let user = Uuid::new_v4();
    let task = Uuid::new_v4();
    sqlx::query("INSERT INTO users(id,email,name,password_hash) VALUES ($1,$2,'Fixture','unused')")
        .bind(user)
        .bind(format!("{user}@example.invalid"))
        .execute(pool)
        .await
        .unwrap();
    sqlx::query("INSERT INTO tasks(id,data_owner,actor_id,conversation_id,title,prompt,idempotency_key,request_hash,state,generation,lease_until,tools_enabled,watched) VALUES($1,ROW($2,NULL)::lumen_data_owner,$2,$1,'Memory','Test',$3,'test','running',1,now()+interval '5 minutes',true,true)")
        .bind(task).bind(user).bind(task.to_string()).execute(pool).await.unwrap();
    (user, task)
}

#[tokio::test]
#[ignore = "requires a fresh migrated LUMEN_TEST_DATABASE_URL and a debug build"]
async fn direct_memory_and_legacy_review() {
    let url = std::env::var("LUMEN_TEST_DATABASE_URL").unwrap();
    let pool = sqlx::PgPool::connect(&url).await.unwrap();
    let (user, task) = running(&pool).await;
    let token = Uuid::new_v4().simple().to_string();
    sqlx::query("INSERT INTO sessions(token_hash,user_id,csrf,expires) VALUES ($1,$2,$3,now()+interval '1 hour')")
        .bind(Sha256::digest(token.as_bytes()).iter().map(|b|format!("{b:02x}")).collect::<String>()).bind(user).bind(&token).execute(&pool).await.unwrap();
    sqlx::query("INSERT INTO memory_preferences(user_id,enabled,learn,solutions) VALUES ($1,false,false,false)").bind(user).execute(&pool).await.unwrap();
    let app = api(&url).await;
    let call = |name, args| tool(&url, task, name, args);
    let save = |args| call("lumen_memory_propose", args);
    let list = || call("lumen_memory_list", json!({}));
    let fact = json!({"title":"Units","body":"Use metric units."});
    // A call forced through the debug seam while the tool is unavailable closes the connection.
    let disabled = save(fact.clone());
    assert!(
        disabled.get("status") == Some(&json!(503)) || disabled["refused"] == 403,
        "{disabled}"
    );
    assert_eq!(
        sqlx::query_scalar::<_, i64>("SELECT count(*) FROM documents WHERE author_id=$1")
            .bind(user)
            .fetch_one(&pool)
            .await
            .unwrap(),
        0
    );
    sqlx::query("UPDATE memory_preferences SET enabled=true WHERE user_id=$1")
        .bind(user)
        .execute(&pool)
        .await
        .unwrap();
    assert_eq!(
        save(json!({"title":"Guide","body":"Steps","kind":"solution"}))["refused"],
        403
    );
    assert_eq!(list(), json!([]));
    let old = browser(
        &app,
        &token,
        "POST",
        &format!("tasks/{task}/proposals"),
        r#"{"title":"Legacy","body":"Old preview"}"#,
    )
    .await;
    // A prior external read is a synthetic receipt, never a network call.
    sqlx::query("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,result,state,delivered_foreign)
                 SELECT $1,id,data_owner,actor_id,'lumen_web_read','{}','{}','completed',true FROM tasks WHERE id=$2")
        .bind(Uuid::new_v4()).bind(task).execute(&pool).await.unwrap();
    assert_eq!(save(fact.clone())["refused"], 403);
    sqlx::query("DELETE FROM assistant_tool_calls WHERE task_id=$1 AND name='lumen_web_read'")
        .bind(task)
        .execute(&pool)
        .await
        .unwrap();
    // The browser forgets the saved version through the normal document route.
    let second = save(json!({"title":"Route","body":"By train"}));
    assert_eq!(second["status"], "gemerkt", "{second}");
    let document = second["id"].as_str().unwrap();
    browser(
        &app,
        &token,
        "DELETE",
        &format!("documents/{document}?revision=1"),
        "",
    )
    .await;
    assert!(
        browser(&app, &token, "GET", &format!("tasks/{task}/sources"), "")
            .await
            .get("remembered")
            .is_none()
    );
    let saved = save(fact);
    assert_eq!(saved["status"], "gemerkt", "{saved}");
    assert_eq!(saved["title"], "Units");
    let id = saved["id"].as_str().unwrap();
    let listed = list();
    assert_eq!(listed[0]["id"], id);
    assert_eq!(listed[0]["holds_foreign"], false);
    // Also validate a memory given to the run at the start, independently of its tool reads.
    sqlx::query("UPDATE tasks SET context_sources=$1 WHERE id=$2")
        .bind(sqlx::types::Json(json!([{"id":id,"revision":1}])))
        .bind(task)
        .execute(&pool)
        .await
        .unwrap();
    let change = json!({"id":id,"revision":1,"title":"Length","body":"Use metres."});
    let edited = save(change.clone());
    assert_eq!(edited["revision"], 2, "{edited}");
    assert_eq!(save(change)["refused"], 409);
    let sources = format!("tasks/{task}/sources");
    let shown = browser(&app, &token, "GET", &sources, "").await;
    assert_eq!(shown["remembered"][0]["title"], "Length");
    assert_eq!(shown["remembered"][0]["id"], id);
    assert_eq!(shown["remembered"][0]["revision"], 2);
    assert!(shown["remembered"][0]["undo"].is_string());
    let forget = |revision| call("lumen_memory_forget", json!({"id":id,"revision":revision}));
    assert_eq!(forget(1)["refused"], 409);
    let gone = forget(2);
    assert_eq!(gone["status"], "vergessen", "{gone}");
    assert_eq!(gone["title"], "Length");
    assert_eq!(gone["id"], id);
    assert_eq!(list(), json!([]));
    assert!(
        browser(&app, &token, "GET", &sources, "")
            .await
            .get("remembered")
            .is_none()
    );
    let cards = browser(&app, &token, "GET", &format!("tasks/{task}/proposals"), "").await;
    assert_eq!(cards.as_array().unwrap().len(), 1);
    assert_eq!(cards[0]["id"], old["id"]);
    let approved = browser(
        &app,
        &token,
        "POST",
        &format!("proposals/{}/approve", old["id"].as_str().unwrap()),
        "{}",
    )
    .await;
    assert_eq!(approved["title"], "Legacy");
    // Once the context source is gone, its origin can no longer be verified.
    assert_eq!(
        save(json!({"title":"Route","body":"By train"}))["refused"],
        403
    );
    // A later generation must not continue with a forgotten source.
    sqlx::query("UPDATE tasks SET generation=generation+1 WHERE id=$1")
        .bind(task)
        .execute(&pool)
        .await
        .unwrap();
    assert_eq!(list()["status"], 503);
}

#[tokio::test]
#[ignore = "requires a fresh migrated LUMEN_TEST_DATABASE_URL and a debug build"]
async fn forget_last_memory_without_a_stored_preference() {
    let url = std::env::var("LUMEN_TEST_DATABASE_URL").unwrap();
    let pool = sqlx::PgPool::connect(&url).await.unwrap();
    let (user, task) = running(&pool).await;
    let id = Uuid::new_v4();
    sqlx::query("INSERT INTO documents(id,data_owner,author_id,kind,title,body,confirmed) VALUES ($1,ROW($2,NULL)::lumen_data_owner,$2,'memory','Only one','Text',true)")
        .bind(id).bind(user).execute(&pool).await.unwrap();
    let read = tool(&url, task, "lumen_memory_read", json!({"id":id}));
    assert_eq!(read["revision"], 1);
    let result = tool(
        &url,
        task,
        "lumen_memory_forget",
        json!({"id":id,"revision":1}),
    );
    assert_eq!(result["status"], "vergessen", "{result}");
}
