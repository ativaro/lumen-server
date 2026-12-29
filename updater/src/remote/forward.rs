//! The second container shares only the peer's network namespace. It has no control
//! socket or installation directory. Preserve the HTTP stream, including upgrades.
use anyhow::{Result, ensure};
use rustls::{
    ClientConfig, RootCertStore,
    pki_types::{CertificateDer, ServerName, pem::PemObject},
};
use std::sync::Arc;
use tokio::{
    io::copy_bidirectional,
    net::{TcpListener, TcpStream},
};
use tokio_rustls::TlsConnector;

pub(crate) async fn run(args: &[String]) -> Result<()> {
    let [mode, web, name, port] = args else {
        anyhow::bail!("Fehlendes Webziel.")
    };
    let tls = match mode.as_str() {
        "pass" => None,
        "tls" => {
            let mut roots = RootCertStore::empty();
            for ca in CertificateDer::pem_file_iter("/root.crt")? {
                roots.add(ca?)?;
            }
            ensure!(!roots.is_empty(), "Zertifikat fehlt.");
            let config = ClientConfig::builder()
                .with_root_certificates(roots)
                .with_no_client_auth();
            Some((
                TlsConnector::from(Arc::new(config)),
                ServerName::try_from(name.clone())?,
            ))
        }
        _ => anyhow::bail!("Unbekannter Webzugang."),
    };
    let port = port.parse::<u16>()?;
    let listener = TcpListener::bind((std::net::Ipv4Addr::LOCALHOST, port)).await?;
    loop {
        let (mut client, _) = listener.accept().await?;
        let web = web.clone();
        let tls = tls.clone();
        tokio::spawn(async move {
            let mut server = TcpStream::connect(web).await?;
            if let Some((connector, name)) = tls {
                let mut stream = connector.connect(name, server).await?;
                copy_bidirectional(&mut client, &mut stream).await?;
            } else {
                copy_bidirectional(&mut client, &mut server).await?;
            }
            Ok::<_, std::io::Error>(())
        });
    }
}
