//! Stateless, process-local logical sessions. These do not grant tool permissions.
use hmac::{Hmac, KeyInit, Mac};
use serde::Serialize;
use sha2::Sha256;

use crate::{Failure, lower_hex};

const INVALID: &str = "invalid or expired logical session capability";

type Signer = Hmac<Sha256>;

pub(super) struct Sessions {
    base_signer: Signer,
    default_principal: String,
}

#[derive(Serialize)]
pub(super) struct Issued {
    session_id: String,
    session_token: String,
}

fn lower_digit(byte: u8) -> Option<u8> {
    match byte {
        b'0'..=b'9' => Some(byte - b'0'),
        b'a'..=b'f' => Some(byte - b'a' + 10),
        _ => None,
    }
}

fn signature_bytes(encoded: &str) -> Option<[u8; 32]> {
    if encoded.len() != 64 {
        return None;
    }
    let mut output = [0; 32];
    for (byte, pair) in output.iter_mut().zip(encoded.as_bytes().as_chunks::<2>().0) {
        *byte = (lower_digit(pair[0])? << 4) | lower_digit(pair[1])?;
    }
    Some(output)
}

impl Sessions {
    pub(super) fn new() -> Result<Self, Failure> {
        // Obtain the signing key and the process principal in one fallible
        // entropy request. Uuid::new_v4() would panic on RNG failure.
        let mut entropy = [0; 40];
        getrandom::fill(&mut entropy).map_err(|_| "fixture session randomness is unavailable")?;
        let (key, principal) = entropy.split_at_mut(32);
        // Keep the existing truncated UUIDv4 representation of the principal.
        principal[6] = (principal[6] & 0x0f) | 0x40;
        Ok(Self {
            base_signer: Signer::new_from_slice(key).expect("HMAC accepts a 32-byte key"),
            default_principal: format!("mcplab-{}", lower_hex(principal)),
        })
    }

    fn signer(&self, nonce: &str) -> Signer {
        // Each request gets an independent MAC state with the same prepared key.
        let mut mac = self.base_signer.clone();
        mac.update(nonce.as_bytes());
        mac
    }

    pub(super) fn issue(&self) -> Result<Issued, Failure> {
        let mut bytes = [0; 16];
        getrandom::fill(&mut bytes).map_err(|_| "fixture session randomness is unavailable")?;
        let nonce = lower_hex(&bytes);
        let tag = self.signer(&nonce).finalize().into_bytes();
        Ok(Issued {
            session_id: format!("mcplab-session-{nonce}"),
            session_token: format!("{nonce}.{}", lower_hex(&tag)),
        })
    }

    pub(super) fn principal(&self, token: Option<&str>) -> Result<String, &'static str> {
        let Some(token) = token else {
            return Ok(self.default_principal.clone());
        };
        // Reject noncanonical lengths before scanning attacker-controlled input.
        if token.len() != 97 {
            return Err(INVALID);
        }
        let (nonce, tag) = token.split_once('.').ok_or(INVALID)?;
        if nonce.len() != 32 || !nonce.bytes().all(|b| lower_digit(b).is_some()) {
            return Err(INVALID);
        }
        let tag = signature_bytes(tag).ok_or(INVALID)?;
        // Use the MAC library's constant-time verification, not string equality.
        self.signer(nonce).verify_slice(&tag).map_err(|_| INVALID)?;
        Ok(format!("mcplab-session-{nonce}"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn generated_default_principal_keeps_uuid_prefix_shape() {
        let sessions = Sessions::new().unwrap();
        let principal = sessions.principal(None).unwrap();
        let suffix = principal.strip_prefix("mcplab-").unwrap();
        assert_eq!(suffix.len(), 16);
        assert!(suffix.bytes().all(|byte| lower_digit(byte).is_some()));
        assert_eq!(suffix.as_bytes()[12], b'4');
        assert_eq!(sessions.principal(None).unwrap(), principal);
    }

    #[test]
    fn signs_rfc4231_and_keeps_distinct_process_scope() {
        let mut key = [0; 32];
        key[..20].fill(0x0b);
        let sessions = Sessions {
            base_signer: Signer::new_from_slice(&key).unwrap(),
            default_principal: "fixture-process".into(),
        };
        assert_eq!(
            lower_hex(&sessions.signer("Hi There").finalize().into_bytes()),
            "b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7"
        );
        let one = sessions.issue().unwrap();
        let other = Sessions {
            base_signer: Signer::new_from_slice(&[1; 32]).unwrap(),
            default_principal: "fixture-other-process".into(),
        };
        assert_eq!(
            sessions.principal(Some(&one.session_token)).unwrap(),
            one.session_id
        );
        assert!(other.principal(Some(&one.session_token)).is_err());
        assert!(
            sessions
                .principal(Some(&one.session_token.to_uppercase()))
                .is_err()
        );
    }

    #[test]
    fn prepared_signer_matches_fresh_state_for_interleaved_requests() {
        let key = [0x5a; 32];
        let sessions = Sessions {
            base_signer: Signer::new_from_slice(&key).unwrap(),
            default_principal: "fixture-process".into(),
        };
        for nonce in ["", "first", "second", "first", "third", ""] {
            let mut fresh = Signer::new_from_slice(&key).unwrap();
            fresh.update(nonce.as_bytes());
            assert_eq!(
                sessions.signer(nonce).finalize().into_bytes(),
                fresh.finalize().into_bytes()
            );
        }
        let one = sessions.issue().unwrap();
        let two = sessions.issue().unwrap();
        assert_ne!(one.session_token, two.session_token);
        for issued in [&one, &two, &one] {
            assert_eq!(
                sessions.principal(Some(&issued.session_token)).unwrap(),
                issued.session_id
            );
        }
    }

    #[test]
    fn principal_rejects_malformed_tokens() {
        let sessions = Sessions {
            base_signer: Signer::new_from_slice(&[7; 32]).unwrap(),
            default_principal: "p".into(),
        };
        // Missing dot separator.
        assert!(sessions.principal(Some("no-dot")).is_err());
        // Bound work before looking for a separator in oversized capabilities.
        let oversized = "0".repeat(1024 * 1024);
        assert_eq!(sessions.principal(Some(&oversized)), Err(INVALID));
        let malformed = "0".repeat(97);
        assert_eq!(sessions.principal(Some(&malformed)), Err(INVALID));
        // Nonce of wrong length.
        assert!(sessions.principal(Some("abc.def")).is_err());
        // Nonce with a non-hex character.
        assert!(
            sessions
                .principal(Some(&format!("{}.", "z".repeat(32))))
                .is_err()
        );
        // Tag of wrong length.
        assert!(
            sessions
                .principal(Some(&format!("{}.{}", "0".repeat(32), "0".repeat(10))))
                .is_err()
        );
        // Valid shape but wrong tag signature.
        let issued = sessions.issue().unwrap();
        let tampered = format!(
            "{}.{}",
            issued.session_token.split('.').next().unwrap(),
            "f".repeat(64)
        );
        assert!(sessions.principal(Some(&tampered)).is_err());
        // None falls back to the default principal.
        assert_eq!(sessions.principal(None).unwrap(), "p");
    }
}
