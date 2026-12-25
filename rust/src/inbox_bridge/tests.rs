use super::*;

fn fixture() -> Profile {
    serde_json::from_value(json!({
        "owner":Uuid::new_v4(),"id":Uuid::new_v4(),"address":"lena@proton.example",
        "senders":["lena@proton.example","studio@atelier.example","shop@atelier.example"],
        "imap_target":Uuid::new_v4(),"smtp_target":Uuid::new_v4(),"dav_target":Uuid::new_v4(),
        "mail_login":"https://private.example/mail/","dav_login":"https://private.example/dav/"
    }))
    .unwrap()
}
#[test]
fn only_operator_confirmed_senders_for_the_same_person() {
    let mut p = fixture();
    let other = Uuid::new_v4();
    assert!(!p.matches(other, p.id));
    let valid = vec![p.senders[1].clone()];
    assert!(p.selection(&valid, &valid[0]).is_ok());
    assert!(p.selection(&valid, &p.address).is_err());
    assert!(
        p.selection(&["someone@example.test".into()], "someone@example.test")
            .is_err()
    );
    assert!(
        p.selection(&[p.address.clone(), p.address.clone()], &p.address)
            .is_err()
    );
    p.mail_login = "http://untrusted.example/".into();
    assert!(p.validate().is_err());
    p.mail_login = "https://user:pw@private.example/".into();
    assert!(p.validate().is_err());
}
#[test]
fn reply_uses_one_active_recipient_and_never_guesses() {
    let p = fixture();
    let selected = &p.senders[..2];
    for (to, cc, want) in [
        (
            "Team <STUDIO@atelier.example>",
            "",
            "studio@atelier.example",
        ),
        ("Team <shop@atelier.example>", "", ""),
        ("Lena <lena@proton.example>", "studio@atelier.example", ""),
        ("list@example.test", "", ""),
        (
            "list@example.test",
            "studio@atelier.example",
            "studio@atelier.example",
        ),
    ] {
        assert_eq!(reply_sender(selected, to, cc), want)
    }
}
#[test]
fn approval_binds_identity_and_never_falls_back_on_revoke() {
    let p = fixture();
    let chosen = p.selection(&p.senders, &p.address).ok().unwrap();
    let row = json!({"address":p.address,"preferences":{"bridge":chosen}});
    let from = &p.senders[1];
    assert_eq!(sender_for(&row, Some(from)).ok().unwrap(), from);
    assert!(sender_for(&row, Some("other@example.test")).is_err());
    assert!(sender_for(&row, Some("")).is_err());
    let regular = json!({"address":p.address});
    assert_eq!(sender_for(&regular, None).ok().unwrap(), p.address);
    assert!(sender_for(&regular, Some(from)).is_err());
}
