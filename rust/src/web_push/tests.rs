//! Against the published example values of RFC 8291 (section 5 and appendix A) and RFC 8292 (section 2.4).
use super::*;
use ring::signature::{ECDSA_P256_SHA256_FIXED, KeyPair, UnparsedPublicKey};

fn decoded(value: &str) -> Vec<u8> {
    URL_SAFE_NO_PAD.decode(value).unwrap()
}

const RECEIVER: &str =
    "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4";
const SENDER: &str =
    "BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8";
const AUTH: &str = "BTBZMqHH6r4Tts7J_aSIgg";

#[test]
fn the_message_is_encrypted_as_rfc_8291_shows_it() {
    let shared = decoded("kyrL1jIIOHEzg3sM2ZWRHDRB62YACZhhSlknJ672kSs");
    let salt: [u8; 16] = decoded("DGv6ra1nlYgDCS1FRnbzlw").try_into().unwrap();
    let plain = decoded("V2hlbiBJIGdyb3cgdXAsIEkgd2FudCB0byBiZSBhIHdhdGVybWVsb24");
    let message = |auth: &str, receiver: &str| {
        seal(
            &shared,
            &decoded(auth),
            &decoded(receiver),
            &decoded(SENDER),
            &salt,
            &plain,
        )
        .unwrap()
    };
    let published = decoded(concat!(
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27ml",
        "mlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPT",
        "pK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN",
    ));
    assert_eq!(message(AUTH, RECEIVER), published);
    // With another secret or for another browser it is not this message.
    assert_ne!(message("AAAAAAAAAAAAAAAAAAAAAA", RECEIVER), published);
    assert_ne!(message(AUTH, SENDER), published);
}

#[test]
fn a_real_message_is_new_each_time_and_needs_a_point_of_the_curve() {
    let auth = decoded(AUTH);
    let first = encrypt(&decoded(RECEIVER), &auth, b"Hallo").unwrap();
    let second = encrypt(&decoded(RECEIVER), &auth, b"Hallo").unwrap();
    // Salt and the sender's key are both new.
    assert_ne!(first[..16], second[..16]);
    assert_ne!(first[21..86], second[21..86]);
    assert_eq!(first.len(), 16 + 4 + 1 + 65 + 5 + 1 + 16);
    let mut off_curve = vec![4; 65];
    off_curve[64] = 5;
    assert!(encrypt(&off_curve, &auth, b"Hallo").is_none());
}

#[test]
fn the_proof_is_built_and_signed_as_rfc_8292_shows_it() {
    let header = "eyJ0eXAiOiJKV1QiLCJhbGciOiJFUzI1NiJ9";
    let claims = "eyJhdWQiOiJodHRwczovL3B1c2guZXhhbXBsZS5uZXQiLCJleHAiOjE0NTM1MjM3NjgsInN1YiI6Im1haWx0bzpwdXNoQGV4YW1wbGUuY29tIn0";
    let signature = decoded(
        "i3CYb7t4xfxCDquptFOepC9GAu_HLGkMlMuCGSK2rpiUfnK9ojFwDXb1JrErtmysazNjjvW2L9OkSSHzvoD1oA",
    );
    let published = decoded(
        "BA1Hxzyi1RUM1b5wjxsn7nGxAszw2u61m164i3MrAIxHF6YK5h4SDYic-dRuU_RCPCfA5aq9ojSwk5Y2EmClBPs",
    );
    let holds = |key: &[u8], input: &str, signature: &[u8]| {
        UnparsedPublicKey::new(&ECDSA_P256_SHA256_FIXED, key)
            .verify(input.as_bytes(), signature)
            .is_ok()
    };
    let input = format!("{header}.{claims}");
    assert!(holds(&published, &input, &signature));
    assert!(!holds(
        &published,
        &format!("{header}.{claims}A"),
        &signature
    ));

    let random = SystemRandom::new();
    let pkcs8 = EcdsaKeyPair::generate_pkcs8(&ECDSA_P256_SHA256_FIXED_SIGNING, &random).unwrap();
    let key = EcdsaKeyPair::from_pkcs8(&ECDSA_P256_SHA256_FIXED_SIGNING, pkcs8.as_ref(), &random)
        .unwrap();
    let public = URL_SAFE_NO_PAD.encode(key.public_key().as_ref());
    let made = proof(
        &key,
        &public,
        "https://push.example.net",
        1_453_523_768,
        "mailto:push@example.com",
    )
    .unwrap();
    let (token, named) = made
        .strip_prefix("vapid t=")
        .unwrap()
        .split_once(", k=")
        .unwrap();
    assert_eq!(named, public);
    // Header and claims are byte for byte the published ones.
    let (signed, own) = token.rsplit_once('.').unwrap();
    assert_eq!(signed, input);
    assert!(holds(key.public_key().as_ref(), signed, &decoded(own)));
    assert!(!holds(&published, signed, &decoded(own)));
}

fn subscription(endpoint: &str, p256dh: &str, auth: &str) -> Subscription {
    Subscription {
        endpoint: endpoint.into(),
        p256dh: p256dh.into(),
        auth: auth.into(),
        iphone: false,
    }
}

#[test]
fn only_a_public_https_address_and_whole_keys_are_taken() {
    // As the push services of the browser makers name their subscriptions: sent to unchanged.
    for address in [
        "https://fcm.googleapis.com/fcm/send/c1-Ab_9:APA91bHun-4x_2",
        "https://updates.push.services.mozilla.com/wpush/v2/gAAAAABk-x_y",
        "https://wns2-par02p.notify.windows.com/w/?token=BQYAAAB%2bx%2fy%3d",
        "https://web.push.apple.com/QGuQyavXutnMH-9_8kQ",
        "https://push.example.net/push/JzLQ3raZJfFBR0aqvOMsLrt54w4rJUsV",
    ] {
        let parts = subscription(address, RECEIVER, AUTH)
            .parts()
            .unwrap_or_else(|| panic!("{address}"));
        assert_eq!(parts.address.as_str(), address);
    }
    for address in [
        "http://push.example.net/x",
        "https://127.0.0.1/x",
        "https://10.0.0.7/x",
        "https://192.168.1.2/x",
        "https://169.254.169.254/latest",
        "https://[::1]/x",
        "https://[fd00::1]/x",
        "https://2130706433/x",
        "https://user:word@push.example.net/x",
        "https://push.example.net:8443/x",
        "https://push.example.net\\@127.0.0.1/x",
        "file:///etc/hosts",
    ] {
        assert!(
            subscription(address, RECEIVER, AUTH).parts().is_none(),
            "{address}"
        );
    }
    let address = "https://push.example.net/x";
    for (p256dh, auth) in [
        ("", AUTH),
        (&RECEIVER[..40], AUTH),
        (AUTH, AUTH),
        (RECEIVER, "BTBZ"),
        (RECEIVER, "not base64url!!!"),
    ] {
        assert!(subscription(address, p256dh, auth).parts().is_none());
    }
    assert!(subscription("https://web.push.apple.com/a", RECEIVER, AUTH).apple());
    assert!(!subscription("https://web.push.apple.com.example.net/a", RECEIVER, AUTH).apple());
}
