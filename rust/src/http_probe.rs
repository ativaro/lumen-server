//! `lumen-backend probe URL --status CODE [--contains TEXT]`: one HTTP request for container health checks
//! and the chart's test pod. No proxy, no redirect, ten seconds, at most 1 MiB of the answer read.
use std::time::Duration;

const USAGE: &str = "usage: lumen-backend probe URL --status CODE [--contains TEXT]";
const BODY: usize = 1024 * 1024;

async fn check(url: &str, status: u16, text: Option<&str>) -> Result<(), String> {
    let client = reqwest::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(10))
        .build()
        .map_err(|error| error.to_string())?;
    let mut response = client
        .get(url)
        .send()
        .await
        .map_err(|error| format!("{url} is unreachable: {error}"))?;
    let actual = response.status().as_u16();
    if actual != status {
        return Err(format!("{url} answered {actual}, expected {status}"));
    }
    let Some(text) = text else {
        return Ok(());
    };
    let mut body = Vec::new();
    while body.len() < BODY
        && let Some(chunk) = response
            .chunk()
            .await
            .map_err(|error| format!("{url} broke off: {error}"))?
    {
        body.extend_from_slice(&chunk);
    }
    if body
        .windows(text.len().max(1))
        .any(|part| part == text.as_bytes())
    {
        Ok(())
    } else {
        Err(format!("{url} does not contain {text:?}"))
    }
}

pub async fn run(arguments: &[String]) -> i32 {
    let (url, status, text) = match arguments {
        [url, flag, status] if flag == "--status" => (url, status, None),
        [url, flag, status, contains, text] if flag == "--status" && contains == "--contains" => {
            (url, status, Some(text.as_str()))
        }
        _ => {
            eprintln!("{USAGE}");
            return 2;
        }
    };
    let Ok(status) = status.parse() else {
        eprintln!("{USAGE}");
        return 2;
    };
    match check(url, status, text).await {
        Ok(()) => 0,
        Err(message) => {
            eprintln!("lumen-backend probe: {message}");
            1
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};

    /// A server that gives every request the same answer.
    async fn answering(reply: &'static str) -> String {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0")
            .await
            .expect("bind");
        let address = listener.local_addr().expect("address");
        tokio::spawn(async move {
            while let Ok((mut stream, _)) = listener.accept().await {
                let mut request = [0u8; 4096];
                let _ = stream.read(&mut request).await;
                let _ = stream.write_all(reply.as_bytes()).await;
            }
        });
        format!("http://{address}/")
    }

    #[tokio::test]
    async fn status_and_text_must_match_and_redirects_are_not_followed() {
        // `main` installs the provider before any mode runs.
        let _ = rustls::crypto::ring::default_provider().install_default();
        let page = answering("HTTP/1.1 200 OK\r\nContent-Length: 21\r\nConnection: close\r\n\r\n<div id=\"root\"></div>").await;
        assert_eq!(check(&page, 200, None).await, Ok(()));
        assert_eq!(check(&page, 200, Some("<div id=\"root\">")).await, Ok(()));
        assert!(check(&page, 200, Some("missing")).await.is_err());
        assert!(
            check(&page, 204, None)
                .await
                .expect_err("status")
                .contains("answered 200")
        );
        let moved = answering("HTTP/1.1 302 Found\r\nLocation: /elsewhere\r\nContent-Length: 0\r\nConnection: close\r\n\r\n").await;
        assert_eq!(check(&moved, 302, None).await, Ok(()));
        assert!(check(&moved, 200, None).await.is_err());
        assert!(
            check("http://127.0.0.1:9/", 200, None)
                .await
                .expect_err("closed")
                .contains("unreachable")
        );
        for wrong in [
            &["http://x/"][..],
            &["http://x/", "--status", "abc"],
            &["http://x/", "--code", "200"],
        ] {
            let wrong = wrong
                .iter()
                .map(|word| word.to_string())
                .collect::<Vec<_>>();
            assert_eq!(run(&wrong).await, 2);
        }
    }
}
