use super::*;

const USERNAME: &str = "synthetic-user-42";
const PASSWORD: &str = "synthetic-password+ä-123";

struct Fake {
    replies: Vec<(u16, Value, Vec<String>)>,
    calls: Vec<Outbound>,
    revoked_after: Option<usize>,
}
impl Transport for Fake {
    async fn check(&mut self) -> Result<(), Stop> {
        if self.revoked_after.is_some_and(|n| self.calls.len() >= n) {
            Err(Stop)
        } else {
            Ok(())
        }
    }
    async fn send(&mut self, request: Outbound) -> Result<Reply, Stop> {
        let (status, body, cookies) = self.replies.get(self.calls.len()).cloned().ok_or(Stop)?;
        self.calls.push(request);
        Ok(Reply {
            status,
            content_type: "application/json".into(),
            identity: true,
            cookies,
            payload: if body.is_null() {
                vec![]
            } else {
                serde_json::to_vec(&body).unwrap()
            },
        })
    }
}

fn login() -> Login {
    Login {
        username: Zeroizing::new(USERNAME.into()),
        password: Zeroizing::new(PASSWORD.into()),
        plaintext: false,
    }
}

async fn execute(steps: Value, replies: Vec<(u16, Value, Vec<String>)>) -> (Value, Vec<Outbound>) {
    let steps = plan(&json!({"kind": "http", "requests": steps})).expect("valid plan");
    let mut fake = Fake {
        replies,
        calls: vec![],
        revoked_after: None,
    };
    let result = send_plan(&mut fake, &steps, &login(), "flow-fixture.example", true).await;
    (result, fake.calls)
}

fn header<'a>(call: &'a Outbound, name: &str) -> Option<&'a str> {
    call.headers
        .iter()
        .find(|(n, _)| n == name)
        .map(|(_, v)| v.as_str())
}

#[tokio::test]
async fn oauth_style_flow_keeps_cookies_captures_and_tokens_inside_connector() {
    let (flow, code, token) = ("flow-ä-42", "code+with&spaces/ä", "access-private-123456");
    let (result, calls) = execute(
        json!([
            {"method":"POST","path":"/auth/start","body":{"client":"https://client.example/"},
             "capture_values":{"flow":"/id"},"expect":{"pointer":"/type","equals":"form"}},
            {"method":"POST","path":"/auth/steps/{flow}","body":{"user":{"$vault":"username"},"password":{"$vault":"password"}},
             "capture_values":{"code":"/result"},"expect":{"pointer":"/type","equals":"complete"}},
            {"method":"POST","path":"/token","encoding":"form_urlencoded",
             "body":{"grant_type":"authorization_code","code":{"$response":"code"},"client":"https://client.example/"},
             "capture_token":"/access_token"},
            {"method":"GET","path":"/protected","expect":{"pointer":"/authenticated","equals":true}},
            {"method":"GET","path":"/reflection"},
        ]),
        vec![
            (200, json!({"id": flow, "type": "form"}), vec!["session=private-cookie-12345; Path=/; HttpOnly".into()]),
            (200, json!({"type": "complete", "result": code}), vec![]),
            (200, json!({"access_token": token}), vec![]),
            (200, json!({"authenticated": true, "state": "ready"}), vec![]),
            (200, json!({"opaque": base64::engine::general_purpose::STANDARD.encode(code)}), vec![]),
        ],
    )
    .await;
    assert!(result.get("error").is_none(), "{result}");
    assert_eq!(calls[1].path, "/auth/steps/flow-%C3%A4-42");
    assert_eq!(
        header(&calls[1], "Cookie"),
        Some("session=private-cookie-12345")
    );
    assert_eq!(
        serde_json::from_slice::<Value>(calls[1].body.as_deref().unwrap()).unwrap(),
        json!({"user": USERNAME, "password": PASSWORD})
    );
    assert_eq!(
        header(&calls[2], "Content-Type"),
        Some("application/x-www-form-urlencoded")
    );
    let form: Vec<(String, String)> = form_urlencoded::parse(calls[2].body.as_deref().unwrap())
        .into_owned()
        .collect();
    assert!(form.contains(&("code".into(), code.into())) && form.len() == 3);
    assert_eq!(
        header(&calls[3], "Authorization"),
        Some(format!("Bearer {token}").as_str())
    );
    let steps = result["steps"].as_array().unwrap();
    assert!(steps[..3].iter().all(|s| s["response_withheld"] == true));
    assert_eq!(
        steps[3]["data"],
        json!({"authenticated": true, "state": "ready"})
    );
    assert_eq!(steps[4]["response_withheld"], true);
    let text = result.to_string();
    for value in [
        USERNAME,
        PASSWORD,
        flow,
        code,
        token,
        "private-cookie-12345",
    ] {
        assert!(!text.contains(value), "{value}");
    }
    assert_eq!(result["http_status"], 200);
}

#[test]
fn invalid_bindings_templates_encodings_and_counts_are_rejected_before_execution() {
    let many = |n: usize| {
        (0..n)
            .map(|i| (format!("x{i}"), json!("/id")))
            .collect::<Map<_, _>>()
    };
    let cases = [
        json!([{"method":"POST","path":"/","body":{"value":{"$response":"missing"}}}]),
        json!([{"method":"GET","path":"/{future}"},{"method":"GET","path":"/","capture_values":{"future":"/id"}}]),
        json!([{"method":"POST","path":"/","body":{"v":{"$response":"self"}},"capture_values":{"self":"/id"}}]),
        json!([{"method":"GET","path":"/","capture_values":{"x":"/id"}},{"method":"GET","path":"/","capture_values":{"x":"/id"}}]),
        json!([{"method":"GET","path":"/","capture_values":{"x":"bad"}}]),
        json!([{"method":"GET","path":"/","capture_values":{"bad-name":"/id"}}]),
        json!([{"method":"POST","path":"/","body":{"v":{"$response":"x","extra":1}}}]),
        json!([{"method":"POST","path":"/","body":{"v":{"$response":12}}}]),
        json!([{"method":"POST","path":"/","body":{"v":{"$vault":"notes"}}}]),
        json!([{"method":"GET","path":"/prefix-{x}"}]),
        json!([{"method":"GET","path":"/{x}/?query={x}"}]),
        json!([{"method":"GET","path":"/{x"}]),
        json!([{"method":"GET","path":"https://elsewhere.example/"}]),
        json!([{"method":"GET","path":"//elsewhere.example/"}]),
        json!([{"method":"GET","path":"/a/../b"}]),
        json!([{"method":"GET","path":"/","body":{}}]),
        json!([{"method":"TRACE","path":"/"}]),
        json!([{"method":"GET","path":"/","extra":1}]),
        json!([{"method":"POST","path":"/","encoding":"xml","body":{}}]),
        json!([{"method":"POST","path":"/","encoding":"form_urlencoded","body":["value"]}]),
        json!([{"method":"POST","path":"/","encoding":"form_urlencoded","body":{"nested":{"x":1}}}]),
        json!([{"method":"POST","path":"/","encoding":"form_urlencoded","body":{"nested":[1]}}]),
        json!([{"method":"POST","path":"/","encoding":"form_urlencoded","body":{"$vault":"password"}}]),
        json!([{"method":"GET","path":"/","capture_values":{"data":"/id"}},
               {"method":"POST","path":"/","encoding":"form_urlencoded","body":{"$response":"data"}}]),
        json!([{"method":"GET","path":"/","capture_values":many(17)}]),
        json!([{"method":"GET","path":"/","expect":{"pointer":"/x"}}]),
        json!([{"method":"GET","path":"/","expect":{"pointer":"/x","equals":[1]}}]),
        json!([]),
        json!(
            (0..13)
                .map(|_| json!({"method":"GET","path":"/"}))
                .collect::<Vec<_>>()
        ),
    ];
    for steps in cases {
        assert!(
            plan(&json!({"kind": "http", "requests": steps})).is_err(),
            "{steps}"
        );
    }
    let spread = (0..3)
        .map(|s| {
            let names = (0..16)
                .map(|i| (format!("x{s}_{i}"), json!("/id")))
                .collect::<Map<_, _>>();
            json!({"method":"GET","path":"/","capture_values":names})
        })
        .collect::<Vec<_>>();
    assert!(plan(&json!({"requests": spread})).is_err());
    let mut deep = json!("x");
    for _ in 0..25 {
        deep = json!([deep]);
    }
    assert!(plan(&json!({"requests":[{"method":"POST","path":"/","body":deep}]})).is_err());
    let large = json!({"requests":[{"method":"POST","path":"/","encoding":"form_urlencoded","body":{"v":"x".repeat(33000)}}]});
    assert!(plan(&large).is_err());
    assert!(plan(&json!({"kind":"mcp","requests":[{"method":"GET","path":"/"}]})).is_err());
}

#[test]
fn stored_action_shape_is_unchanged_and_roundtrips() {
    let old = json!({"kind":"http","requests":[{"method":"GET","path":"/","body":null,"capture_token":null,"expect":null}]});
    assert_eq!(dump(&plan(&old).unwrap()), old);
    let explicit = json!({"kind":"http","requests":[{"method":"GET","path":"/","body":null,"encoding":"json","capture_values":{},"capture_token":null,"expect":null}]});
    assert_eq!(dump(&plan(&explicit).unwrap()), old);
    let minimal = json!({"requests":[{"method":"GET","path":"/"}]});
    assert_eq!(dump(&plan(&minimal).unwrap()), old);
    let full = json!({"kind":"http","requests":[{"method":"POST","path":"/t","body":{"a":1},"encoding":"form_urlencoded",
        "capture_values":{"v":"/id"},"capture_token":"/t","expect":{"pointer":"/ok","equals":1.0}}]});
    assert_eq!(dump(&plan(&full).unwrap()), full);
}

#[tokio::test]
async fn captured_path_segments_cannot_change_targets_or_carry_credentials() {
    for value in [
        json!("../admin"),
        json!("a/b"),
        json!("a?b"),
        json!("%2e%2e"),
        json!(""),
        json!(12),
        json!(PASSWORD),
        json!("a b"),
    ] {
        let (result, calls) = execute(
            json!([{"method":"GET","path":"/","capture_values":{"id":"/id"}},{"method":"GET","path":"/items/{id}"}]),
            vec![(200, json!({"id": value}), vec![]), (200, json!({}), vec![])],
        )
        .await;
        assert_eq!(result["error"], "plan_stopped", "{value}");
        assert_eq!(result["uncertain"], false);
        assert_eq!(calls.len(), 1);
    }
    let (result, calls) = execute(
        json!([{"method":"GET","path":"/","capture_values":{"id":"/id"}},{"method":"GET","path":"/items/{id}"}]),
        vec![(200, json!({"id": "item-7"}), vec![]), (200, json!({"name": "visible"}), vec![])],
    )
    .await;
    assert_eq!(calls[1].path, "/items/item-7");
    // Captured path use withholds the second response as well.
    assert_eq!(result["steps"][1]["response_withheld"], true);
}

#[tokio::test]
async fn session_cookies_cannot_escape_as_url_segments_and_secrets_are_withheld() {
    let (result, calls) = execute(
        json!([{"method":"POST","path":"/login","body":{"p":{"$vault":"password"}},"capture_values":{"next":"/next"}},
               {"method":"GET","path":"/{next}"}]),
        vec![
            (200, json!({"next": "cookie-value-123"}), vec!["sid=cookie-value-123; Path=/".into()]),
            (200, json!({}), vec![]),
        ],
    )
    .await;
    assert_eq!(result["error"], "plan_stopped");
    assert_eq!(result["uncertain"], true);
    assert_eq!(calls.len(), 1);
    for payload in [
        json!({"echo": base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(PASSWORD)}),
        json!({"echo": PASSWORD.replace('+', "%2B").replace('ä', "%C3%A4")}),
        json!({"nested": {"access_token": "fresh"}}),
        json!({"Set-Cookie": "x"}),
    ] {
        let (result, _) = execute(
            json!([{"method":"POST","path":"/login","body":{"p":{"$vault":"password"}}},{"method":"GET","path":"/me"}]),
            vec![(200, json!({}), vec![]), (200, payload.clone(), vec![])],
        )
        .await;
        let step = &result["steps"][1];
        assert_eq!(step["response_withheld"], true, "{payload}");
        assert!(step.get("data").is_none());
    }
}

#[tokio::test]
async fn protocol_errors_expectations_and_failures_stop_before_the_next_write() {
    for batch in [
        json!({"jsonrpc":"2.0","error":{"code":-1},"id":1}),
        json!([{"jsonrpc":"2.0","result":1},{"jsonrpc":"2.0","error":{"code":1}}]),
    ] {
        let (result, calls) = execute(
            json!([{"method":"POST","path":"/rpc","body":{"m":"x"}},{"method":"POST","path":"/write","body":{}}]),
            vec![(200, batch, vec![]), (200, json!({}), vec![])],
        )
        .await;
        assert_eq!(result["error"], "rpc_error");
        assert_eq!(result["steps"][0]["protocol_error"], true);
        assert_eq!(calls.len(), 1);
    }
    for actual in [json!(1), json!("1"), json!(true), Value::Null] {
        let (result, calls) = execute(
            json!([{"method":"GET","path":"/","expect":{"pointer":"/ok","equals":1.0}},{"method":"POST","path":"/w","body":{}}]),
            vec![(200, json!({"ok": actual}), vec![]), (200, json!({}), vec![])],
        )
        .await;
        assert_eq!(result["error"], "response_check_failed", "{actual}");
        assert_eq!(result["steps"][0]["expectation_met"], false);
        assert_eq!(calls.len(), 1);
    }
    let (result, calls) = execute(
        json!([{"method":"POST","path":"/login","body":{}},{"method":"POST","path":"/w","body":{}}]),
        vec![(401, json!({"error": "denied"}), vec![]), (200, json!({}), vec![])],
    )
    .await;
    assert_eq!(result["http_status"], 401);
    assert!(result.get("error").is_none());
    assert_eq!(calls.len(), 1);
    // Revocation between steps stops without replaying an uncertain write.
    let steps =
        plan(&json!({"requests":[{"method":"POST","path":"/a","body":{}},{"method":"POST","path":"/b","body":{}}]})).unwrap();
    let mut fake = Fake {
        replies: vec![(200, json!({}), vec![]); 2],
        calls: vec![],
        revoked_after: Some(1),
    };
    let result = send_plan(&mut fake, &steps, &login(), "h.example", true).await;
    assert_eq!(result["error"], "plan_stopped");
    assert_eq!(result["uncertain"], true);
    assert_eq!(fake.calls.len(), 1);
}

#[tokio::test]
async fn missing_capture_is_not_null_and_bound_values_keep_their_json_type() {
    let (result, _) = execute(
        json!([{"method":"GET","path":"/","capture_values":{"v":"/missing"}}]),
        vec![(200, json!({"present": 1}), vec![])],
    )
    .await;
    assert_eq!(result["error"], "plan_stopped");
    let (result, calls) = execute(
        json!([{"method":"GET","path":"/","capture_values":{"v":"/value","n":"/none"}},
               {"method":"POST","path":"/","body":{"v":{"$response":"v"},"n":{"$response":"n"}}},
               {"method":"POST","path":"/f","encoding":"form_urlencoded","body":{"v":{"$response":"v"},"b":true}}]),
        vec![(200, json!({"value": 12.5, "none": null}), vec![]), (200, json!({}), vec![]), (200, json!({}), vec![])],
    )
    .await;
    assert!(result.get("error").is_none(), "{result}");
    assert_eq!(
        serde_json::from_slice::<Value>(calls[1].body.as_deref().unwrap()).unwrap(),
        json!({"v": 12.5, "n": null})
    );
    assert_eq!(calls[2].body.as_deref().unwrap(), b"b=true&v=12.5");
    let (result, _) = execute(
        json!([{"method":"GET","path":"/","capture_values":{"v":"/value"}}]),
        vec![(200, json!({"value": "x".repeat(4097)}), vec![])],
    )
    .await;
    assert_eq!(result["error"], "plan_stopped");
}

#[test]
fn cookie_jar_keeps_path_secure_domain_and_deletion_rules() {
    let mut jar = Jar::default();
    jar.store(
        &[
            "a=1; Path=/".into(),
            "b=2; Path=/api; Secure".into(),
            "c=3; Domain=other.example".into(),
            "d=4; Domain=.flow.example; Path=/".into(),
            "e=5".into(),
        ],
        "app.flow.example",
        "/login/form?x=1",
    );
    assert_eq!(
        jar.header("/api/items", true).as_deref(),
        Some("b=2; a=1; d=4")
    );
    assert_eq!(jar.header("/api/items", false).as_deref(), Some("a=1; d=4"));
    assert_eq!(jar.header("/apix", true).as_deref(), Some("a=1; d=4"));
    assert_eq!(
        jar.header("/login/next", true).as_deref(),
        Some("e=5; a=1; d=4")
    );
    jar.store(
        &[
            "a=; Max-Age=0; Path=/".into(),
            "d=4; Path=/; Expires=Thu, 01 Jan 1970 00:00:00 GMT".into(),
        ],
        "app.flow.example",
        "/",
    );
    assert_eq!(jar.header("/", true), None);
    let mut nested = Jar::default();
    nested.store(
        &[
            "x=1; Domain=example".into(),
            "y=2; Domain=example.com".into(),
        ],
        "a.b.example.com",
        "/",
    );
    assert_eq!(nested.header("/", true), None);
}

#[test]
fn secret_forms_match_python_spellings() {
    let forms = forms("a b+ä\"/");
    assert_eq!(forms[6], "a%20b%2B%C3%A4%22%2F");
    assert_eq!(forms[7], "a+b%2B%C3%A4%22%2F");
    assert_eq!(forms[8], "a b+\\u00e4\\\"/");
    assert_eq!(forms[5], "6120622bc3a4222f");
    assert_eq!(ascii_json("😀\u{7f}\n"), "\\ud83d\\ude00\\u007f\\n");
}

#[test]
fn delays_are_bounded_integers_and_absent_when_zero() {
    let one = |delay: Value| json!({"requests": [{"method": "GET", "path": "/", "delay_before_ms": delay}]});
    for bad in [
        json!(-1),
        json!(10_001),
        json!(1.5),
        json!("100"),
        json!(true),
        json!(null),
    ] {
        assert!(plan(&one(bad.clone())).is_err(), "{bad}");
    }
    let zero = dump(&plan(&one(json!(0))).unwrap());
    assert!(zero["requests"][0].get("delay_before_ms").is_none());
    let timed = json!({"kind":"http","requests":[{"method":"GET","path":"/","body":null,"capture_token":null,"expect":null,"delay_before_ms":2500}]});
    assert_eq!(dump(&plan(&timed).unwrap()), timed);
    let total = |a: u64, b: u64| {
        json!({"requests": [
        {"method": "GET", "path": "/a", "delay_before_ms": a},
        {"method": "GET", "path": "/b", "delay_before_ms": b}]})
    };
    assert!(plan(&total(5_000, 5_000)).is_ok());
    assert!(plan(&total(5_000, 5_001)).is_err());
}

#[tokio::test]
async fn waits_recheck_authority_and_stop_when_it_ends() {
    let steps = json!([
        {"method": "GET", "path": "/first"},
        {"method": "POST", "path": "/second", "body": {}, "delay_before_ms": 1200}]);
    let started = tokio::time::Instant::now();
    let (result, calls) = execute(
        steps.clone(),
        vec![(200, json!({}), vec![]), (200, json!({}), vec![])],
    )
    .await;
    assert_eq!(calls.len(), 2);
    assert!(started.elapsed() >= Duration::from_millis(1200));
    assert_eq!(result["http_status"], 200);

    // Revoked during the wait: the delayed write is never sent.
    struct Revoking(Fake, u32);
    impl Transport for Revoking {
        async fn check(&mut self) -> Result<(), Stop> {
            self.1 += 1;
            if self.1 > 2 { Err(Stop) } else { Ok(()) }
        }
        async fn send(&mut self, request: Outbound) -> Result<Reply, Stop> {
            self.0.send(request).await
        }
    }
    let plan = plan(&json!({"requests": steps})).unwrap();
    let mut revoking = Revoking(
        Fake {
            replies: vec![(200, json!({}), vec![]); 2],
            calls: vec![],
            revoked_after: None,
        },
        0,
    );
    let stopped = send_plan(&mut revoking, &plan, &login(), "flow-fixture.example", true).await;
    assert_eq!(revoking.0.calls.len(), 1);
    assert_eq!(stopped["error"], "plan_stopped");
    assert_eq!(stopped["uncertain"], true);
}
