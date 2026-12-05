//! Windows build: legacy DSA user keys need OpenSSL, which this build does not include.

use std::path::Path;

pub struct DsaUserKey;

/// DSA PEM keys are reported clearly instead of failing deep inside libssh2.
pub fn load_dsa_pem(path: &Path, _passphrase: &str) -> Result<Option<DsaUserKey>, String> {
    let data = std::fs::read(path).map_err(|e| format!("{}: {e}", path.display()))?;
    if data.starts_with(b"-----BEGIN DSA PRIVATE KEY-----") {
        return Err("Legacy DSA keys are not supported in the Windows build. Prefer Ed25519 or RSA.".into());
    }
    Ok(None)
}

pub fn userauth(_sess: &ssh2::Session, _user: &str, _key: &DsaUserKey) -> Result<(), String> {
    Err("Legacy DSA keys are not supported in the Windows build.".into())
}
