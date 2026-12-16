//! Stateless, process-local logical sessions. These do not grant tool permissions.
use hmac::{Hmac, KeyInit, Mac};
use serde::Serialize;
use sha2::Sha256;

use crate::Failure;

const INVALID: &str = "invalid or expired logical session capability";
const HEX: &[u8; 16] = b"0123456789abcdef";

type Signer = Hmac<Sha256>;

pub(super) struct Sessions {
    key: [u8; 32],
    default_principal: String,
}

#[derive(Serialize)]
pub(super) struct Issued {
    session_id: String,
    session_token: String,
}

fn encode_hex(bytes: &[u8]) -> String {
    let mut result = String::with_capacity(bytes.len() * 2);
    for &byte in bytes {
        result.push(char::from(HEX[usize::from(byte >> 4)]));
        result.push(char::from(HEX[usize::from(byte & 0x0f)]));
    }
    result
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
        let mut key = [0; 32];
        getrandom::fill(&mut key).map_err(|_| "fixture session randomness is unavailable")?;
        Ok(Self {
            key,
            default_principal: format!(
                "mcplab-{}",
                &uuid::Uuid::new_v4().simple().to_string()[..16]
            ),
        })
    }

    fn signer(&self, nonce: &str) -> Signer {
        let mut mac = Signer::new_from_slice(&self.key).expect("HMAC accepts a 32-byte key");
        mac.update(nonce.as_bytes());
        mac
    }

    pub(super) fn issue(&self) -> Result<Issued, Failure> {
        let mut bytes = [0; 16];
        getrandom::fill(&mut bytes).map_err(|_| "fixture session randomness is unavailable")?;
        let nonce = encode_hex(&bytes);
        let tag = self.signer(&nonce).finalize().into_bytes();
        Ok(Issued {
            session_id: format!("mcplab-session-{nonce}"),
            session_token: format!("{nonce}.{}", encode_hex(&tag)),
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
    fn signs_rfc4231_and_keeps_distinct_process_scope() {
        let mut key = [0; 32];
        key[..20].fill(0x0b);
        let sessions = Sessions {
            key,
            default_principal: "fixture-process".into(),
        };
        assert_eq!(
            encode_hex(&sessions.signer("Hi There").finalize().into_bytes()),
            "b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7"
        );
        let one = sessions.issue().unwrap();
        let other = Sessions {
            key: [1; 32],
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
    fn principal_rejects_malformed_tokens() {
        let sessions = Sessions {
            key: [7; 32],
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
