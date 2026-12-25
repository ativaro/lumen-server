use super::*;
const ORIGINAL: &str = "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:uid-1\r\nFN:Mara\r\nEMAIL;TYPE=home:a@example.test\r\nEMAIL:b@example.test\r\nX-EXTRA:unchanged\r\nNOTE:Long\r\n  note\r\nEND:VCARD\r\n";
#[test]
fn edits_keep_secondary_addresses_unknown_properties_and_identity() {
    let mut input = fields(ORIGINAL).ok().unwrap();
    assert_eq!(input.note, "Long note");
    input.note = "Test, \nEND:VCARD\nBEGIN:VCARD".into();
    input.email = "c@example.test".into();
    let edited = patch(Some(ORIGINAL), "uid-1", &input).ok().unwrap();
    assert!(edited.contains("EMAIL;TYPE=home:c@example.test\r\nEMAIL:b@example.test"));
    assert!(edited.contains("X-EXTRA:unchanged"));
    assert_eq!(edited.matches("\r\nEND:VCARD").count(), 1);
    assert_eq!(fields(&edited).ok().unwrap().note, input.note);
}
#[test]
fn conditional_revision_includes_contents_and_only_one_card() {
    assert_ne!(
        revision("\"1\"", ORIGINAL),
        revision("\"1\"", &ORIGINAL.replace("Mara", "Joe"))
    );
    assert!(fields(&ORIGINAL.repeat(2)).is_err());
    assert!(fields("BEGIN:VCARD\r\nUID:one\r\nUID:two\r\nEND:VCARD").is_err());
}

// HTTP inside this test only. The production client still requires pinned HTTPS.
// The identity is the vCard UID, never a vendor-specific URI or file extension.
#[tokio::test]
async fn protocol_discovery_follows_advertised_paths_and_preserves_conditions() {
    let _ = rustls::crypto::ring::default_provider().install_default();
    use axum::{
        Router,
        body::Bytes,
        http::{HeaderMap, Method, Uri},
    };
    use std::sync::{Arc, Mutex};
    for prefix in ["/books/v1", "/service-renamed/people"] {
        let doc = Arc::new(Mutex::new(None::<String>));
        let contents = doc.clone();
        let peer=Router::new().fallback(move|verb:Method,uri:Uri,h:HeaderMap,body:Bytes|{
            let store=contents.clone();
            async move {
                assert_eq!(h["authorization"],"Basic fixture");
                let path=uri.path();
                let xml=|href:&str,props:&str|format!(r#"<D:response><D:href>{href}</D:href><D:propstat><D:prop>{props}</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"#);
                let mut card=store.lock().unwrap();
                let node=match (verb.as_str(),path){
                   ("PROPFIND","/root")=>xml(path,"<D:current-user-principal><D:href>/principal</D:href></D:current-user-principal>"),
                   ("PROPFIND","/principal")=>xml(path,"<A:addressbook-home-set><D:href>/home/</D:href></A:addressbook-home-set>"),
                   ("PROPFIND","/home/")=>{
                       assert_eq!(h["depth"],"1");
                       xml(prefix,"<D:resourcetype><A:addressbook/></D:resourcetype>")
                   },
                   ("PROPFIND","/ambiguous")=>[xml("/a/","<D:resourcetype><A:addressbook/></D:resourcetype>"),xml("/b/","<D:resourcetype><A:addressbook/></D:resourcetype>")].concat(),
                   ("PROPFIND","/moved")=>xml("https://another.invalid/book","<D:resourcetype><A:addressbook/></D:resourcetype>"),
                   ("REPORT",_)=>{
                       assert_eq!(path,format!("{prefix}/"));
                       assert!(String::from_utf8_lossy(&body).contains("addressbook-query"));
                       card.as_ref().map(|raw|xml(&format!("{prefix}/arbitrary-id"),&format!("<D:getetag>\"tag\"</D:getetag><A:address-data>{raw}</A:address-data>"))).unwrap_or_default()
                   },
                   ("PUT",_)=>{
                       if card.is_some(){
                           assert_eq!(path,format!("{prefix}/arbitrary-id"));
                           assert_eq!(h["if-match"],"\"tag\"");
                       }else{
                           assert_eq!(h["if-none-match"],"*");
                           assert!(path.starts_with(&format!("{prefix}/")));
                       }
                       let raw=String::from_utf8(body.to_vec()).unwrap();
                       if raw.contains("FN:Conflict"){return (StatusCode::PRECONDITION_FAILED,String::new())}
                       *card=Some(raw);
                       return (StatusCode::CREATED,String::new())
                   },
                   ("DELETE",_)=>{
                       assert_eq!(path,format!("{prefix}/arbitrary-id"));
                       assert_eq!(h["if-match"],"\"tag\"");
                       *card=None;
                       return (StatusCode::NO_CONTENT,String::new())
                   },
                   _=>panic!("unexpected DAV resource"),
                };
                (StatusCode::MULTI_STATUS,format!(r#"<D:multistatus xmlns:D="DAV:" xmlns:A="urn:ietf:params:xml:ns:carddav">{node}</D:multistatus>"#))
            }
        });
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base =
            reqwest::Url::parse(&format!("http://{}/", listener.local_addr().unwrap())).unwrap();
        let server = tokio::spawn(async move { axum::serve(listener, peer).await.unwrap() });
        let client = Client {
            bridge: false,
            base,
            authorization: "Basic fixture".to_string(),
            http: reqwest::Client::builder()
                .no_proxy()
                .timeout(Duration::from_secs(3))
                .build()
                .unwrap(),
        };
        assert!(client.addressbook("/ambiguous").await.is_err());
        assert!(client.addressbook("/moved").await.is_err());
        let book = client.addressbook("/root").await.ok().unwrap();
        let owner = Uuid::new_v4();
        let fields = |s: &str| {
            Some(Fields {
                name: s.into(),
                ..Default::default()
            })
        };
        let added = book
            .save_card(
                owner,
                &[],
                Change {
                    id: Uuid::new_v4(),
                    previous: None,
                    value: fields("Mara"),
                    delete: false,
                },
            )
            .await
            .ok()
            .unwrap();
        assert_eq!(added.len(), 1);
        let edit = |v: Option<Fields>, delete| Change {
            id: added[0].id(owner),
            previous: Some(revision(&added[0].etag, &added[0].raw)),
            value: v,
            delete,
        };
        assert!(
            book.save_card(owner, &added, edit(None, false))
                .await
                .is_err()
        );
        let conflict = book
            .save_card(owner, &added, edit(fields("Conflict"), false))
            .await;
        assert_eq!(conflict.err().unwrap().0, StatusCode::CONFLICT);
        let updated = book
            .save_card(owner, &added, edit(fields("New"), false))
            .await
            .ok()
            .unwrap();
        assert_eq!(updated[0].fields.name, "New");
        assert!(
            book.save_card(owner, &updated, edit(None, true))
                .await
                .is_err()
        );
        let deletion = Change {
            id: updated[0].id(owner),
            previous: Some(revision(&updated[0].etag, &updated[0].raw)),
            value: None,
            delete: true,
        };
        assert!(
            book.save_card(owner, &updated, deletion)
                .await
                .ok()
                .unwrap()
                .is_empty()
        );
        assert!(doc.lock().unwrap().is_none());
        server.abort();
    }
}
