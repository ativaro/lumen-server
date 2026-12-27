//! A certificate held fast. A system of the Infrastructure app whose web interface shows a
//! certificate no authority vouches for (self-signed, or issued for another name) is reached
//! like an SSH system with its pinned host key: the owner compares the fingerprint once, and
//! from then on exactly this certificate is accepted for this system and no other. The
//! handshake signature is always verified, so the peer must hold the certificate's private key.
use rustls::{
    DigitallySignedStruct, SignatureScheme,
    client::danger::{HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier},
    crypto::{CryptoProvider, verify_tls12_signature, verify_tls13_signature},
    pki_types::{CertificateDer, ServerName, UnixTime},
};
use sha2::{Digest, Sha256};
use std::sync::Arc;

/// The fingerprint of a certificate as it is shown and stored: `SHA256:` and 64 hex digits.
pub(crate) fn fingerprint(certificate: &[u8]) -> String {
    let digest = Sha256::digest(certificate);
    let hex: String = digest.iter().map(|byte| format!("{byte:02x}")).collect();
    format!("SHA256:{hex}")
}

pub(crate) fn valid(pin: &str) -> bool {
    pin.strip_prefix("SHA256:").is_some_and(|hex| {
        hex.len() == 64 && hex.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
    })
}

/// Accepts the one certificate with this fingerprint, or, without one, any certificate: that is
/// only for reading which certificate a system shows, never for sending anything.
#[derive(Debug)]
struct Held {
    pin: Option<String>,
    provider: Arc<CryptoProvider>,
}

impl ServerCertVerifier for Held {
    fn verify_server_cert(
        &self,
        shown: &CertificateDer<'_>,
        _intermediates: &[CertificateDer<'_>],
        _name: &ServerName<'_>,
        _ocsp: &[u8],
        _now: UnixTime,
    ) -> Result<ServerCertVerified, rustls::Error> {
        match &self.pin {
            Some(pin) if *pin != fingerprint(shown) => Err(rustls::Error::InvalidCertificate(
                rustls::CertificateError::ApplicationVerificationFailure,
            )),
            _ => Ok(ServerCertVerified::assertion()),
        }
    }

    fn verify_tls12_signature(
        &self,
        message: &[u8],
        certificate: &CertificateDer<'_>,
        signature: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, rustls::Error> {
        verify_tls12_signature(
            message,
            certificate,
            signature,
            &self.provider.signature_verification_algorithms,
        )
    }

    fn verify_tls13_signature(
        &self,
        message: &[u8],
        certificate: &CertificateDer<'_>,
        signature: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, rustls::Error> {
        verify_tls13_signature(
            message,
            certificate,
            signature,
            &self.provider.signature_verification_algorithms,
        )
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        self.provider
            .signature_verification_algorithms
            .supported_schemes()
    }
}

fn config(pin: Option<&str>) -> Option<rustls::ClientConfig> {
    let provider = Arc::new(rustls::crypto::ring::default_provider());
    let held = Held {
        pin: pin.map(str::to_owned),
        provider: provider.clone(),
    };
    Some(
        rustls::ClientConfig::builder_with_provider(provider)
            .with_safe_default_protocol_versions()
            .ok()?
            .dangerous()
            .with_custom_certificate_verifier(Arc::new(held))
            .with_no_client_auth(),
    )
}

/// TLS settings that accept exactly the certificate with this fingerprint.
pub(crate) fn pinned(pin: &str) -> Option<rustls::ClientConfig> {
    valid(pin).then(|| config(Some(pin))).flatten()
}

/// The fingerprint of the certificate a system shows right now, read in a handshake that sends
/// no request. `None` if nothing there speaks TLS.
pub(crate) async fn shown(host: &str, address: std::net::SocketAddr) -> Option<String> {
    let name = ServerName::try_from(host.to_owned()).ok()?;
    crate::held::network();
    let stream = tokio::net::TcpStream::connect(address).await.ok()?;
    let session = tokio_rustls::TlsConnector::from(Arc::new(config(None)?))
        .connect(name, stream)
        .await
        .ok()?;
    let certificates = session.get_ref().1.peer_certificates()?;
    Some(fingerprint(certificates.first()?))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_pin_is_the_sha256_of_the_certificate_and_nothing_else() {
        let pin = fingerprint(b"certificate");
        assert_eq!(pin.len(), 71);
        assert!(valid(&pin) && pinned(&pin).is_some());
        for wrong in [
            "",
            "SHA256:",
            "sha256:00",
            &pin[..70],
            &pin.to_uppercase(),
            &format!("{pin}0"),
        ] {
            assert!(!valid(wrong) && pinned(wrong).is_none(), "{wrong}");
        }
        let held = |pin: Option<&str>| Held {
            pin: pin.map(str::to_owned),
            provider: Arc::new(rustls::crypto::ring::default_provider()),
        };
        let check = |held: &Held, der: &'static [u8]| {
            held.verify_server_cert(
                &CertificateDer::from(der),
                &[],
                &ServerName::try_from("device.example").unwrap(),
                &[],
                UnixTime::now(),
            )
            .is_ok()
        };
        assert!(check(&held(Some(&pin)), b"certificate"));
        assert!(!check(&held(Some(&pin)), b"another certificate"));
        assert!(check(&held(None), b"another certificate"));
    }
}
