use anyhow::{Result, anyhow};
use chrono::{DateTime, Duration, Utc};
use hmac::{Hmac, Mac};
use list_contracts::{BridgeEvidenceSubmissionV1, BridgeHeartbeatV1, ReadOnlyReceiptV1};
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    sync::{Arc, Mutex},
};

type HmacSha256 = Hmac<Sha256>;

#[derive(Clone)]
pub(crate) struct BridgeAuthenticator {
    secret: Option<Arc<Vec<u8>>>,
    used_nonces: Arc<Mutex<HashMap<String, DateTime<Utc>>>>,
}

impl BridgeAuthenticator {
    pub fn new(secret: Option<String>) -> Self {
        Self {
            secret: secret.map(|value| Arc::new(value.into_bytes())),
            used_nonces: Arc::new(Mutex::new(HashMap::new())),
        }
    }

    pub fn verify_heartbeat(&self, heartbeat: &BridgeHeartbeatV1) -> Result<()> {
        heartbeat.validate()?;
        self.verify(
            &heartbeat.nonce,
            heartbeat.sent_at,
            heartbeat.signing_payload().as_bytes(),
            &heartbeat.signature,
        )
    }

    pub fn configured(&self) -> bool {
        self.secret.is_some()
    }

    pub fn verify_readonly_receipt(&self, receipt: &ReadOnlyReceiptV1) -> Result<()> {
        receipt.validate()?;
        self.verify(
            &receipt.nonce,
            receipt.issued_at,
            receipt.signing_payload().as_bytes(),
            &receipt.signature,
        )
    }

    pub fn verify_evidence_submission(
        &self,
        submission: &BridgeEvidenceSubmissionV1,
    ) -> Result<()> {
        submission.validate()?;
        let evidence_digest = hex::encode(Sha256::digest(
            submission.canonical_evidence_json().as_bytes(),
        ));
        self.verify(
            &submission.nonce,
            submission.issued_at,
            submission
                .signing_payload_with_digest(&evidence_digest)
                .as_bytes(),
            &submission.signature,
        )
    }

    fn verify(
        &self,
        nonce: &str,
        issued_at: DateTime<Utc>,
        payload: &[u8],
        signature: &str,
    ) -> Result<()> {
        let secret = self.secret.as_ref().ok_or_else(|| {
            anyhow!("bridge authentication is not configured; LIST_BRIDGE_SHARED_SECRET must contain at least 32 characters")
        })?;
        let now = Utc::now();
        if (now - issued_at).abs() > Duration::minutes(5) {
            return Err(anyhow!(
                "bridge message is outside the five-minute replay window"
            ));
        }
        if nonce.len() < 16 {
            return Err(anyhow!("bridge nonce must contain at least 16 characters"));
        }
        let signature =
            hex::decode(signature).map_err(|_| anyhow!("invalid bridge signature encoding"))?;
        let mut mac = HmacSha256::new_from_slice(secret).expect("HMAC accepts arbitrary key sizes");
        mac.update(payload);
        mac.verify_slice(&signature)
            .map_err(|_| anyhow!("bridge signature verification failed"))?;

        let mut used = self
            .used_nonces
            .lock()
            .map_err(|_| anyhow!("bridge nonce store unavailable"))?;
        used.retain(|_, value| now - *value < Duration::minutes(10));
        if used.contains_key(nonce) {
            return Err(anyhow!("bridge nonce was already used"));
        }
        used.insert(nonce.to_owned(), now);
        Ok(())
    }
}

#[cfg(test)]
fn sign_payload(secret: &str, payload: &str) -> String {
    let mut mac =
        HmacSha256::new_from_slice(secret.as_bytes()).expect("HMAC accepts arbitrary key sizes");
    mac.update(payload.as_bytes());
    hex::encode(mac.finalize().into_bytes())
}

#[cfg(test)]
mod tests {
    use super::*;
    use list_contracts::{BRIDGE_HEARTBEAT_SCHEMA_V1, BridgeHeartbeatV1};

    #[test]
    fn signature_is_verified_once_and_replay_is_denied() {
        let secret = "0123456789abcdef0123456789abcdef";
        let auth = BridgeAuthenticator::new(Some(secret.to_owned()));
        let mut heartbeat = BridgeHeartbeatV1 {
            schema_version: BRIDGE_HEARTBEAT_SCHEMA_V1.to_owned(),
            bridge_id: "bridge-test".to_owned(),
            organization_id: "org-local".to_owned(),
            version: "0.1.0".to_owned(),
            sent_at: Utc::now(),
            nonce: "nonce-0123456789abcdef".to_owned(),
            systems_observed: 2,
            signature: String::new(),
        };
        heartbeat.signature = sign_payload(secret, &heartbeat.signing_payload());
        auth.verify_heartbeat(&heartbeat).unwrap();
        assert!(auth.verify_heartbeat(&heartbeat).is_err());
    }
}
