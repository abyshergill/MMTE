//! Legacy `ssh-dss` user keys (RFC 4253), for old devices that only accept DSA.
//!
//! libssh2 is built without DSA, so the key is loaded and used for signing here and handed to
//! libssh2 through its sign-callback API. Only for *user* authentication: DSA is never offered
//! as a host-key algorithm.

use openssl::bn::BigNumRef;
use openssl::dsa::Dsa;
use openssl::pkey::{Id, PKey, Private};
use std::ffi::{c_int, c_uchar, c_void};
use std::path::Path;

pub const WEAK_KEY: &str = "SSH DSA requires a 1024-bit key with a 160-bit subgroup. Prefer Ed25519 or RSA.";

const HEADERS: [&str; 3] = ["-----BEGIN DSA PRIVATE KEY-----", "-----BEGIN PRIVATE KEY-----", "-----BEGIN ENCRYPTED PRIVATE KEY-----"];

pub struct DsaUserKey {
    key: Dsa<Private>,
}

/// Load `path` if it is a PEM DSA private key. `Ok(None)`: not a DSA key in PEM form (let
/// libssh2 handle it). `Err`: a DSA key that cannot be used (wrong passphrase, wrong size).
pub fn load_dsa_pem(path: &Path, passphrase: &str) -> Result<Option<DsaUserKey>, String> {
    let data = std::fs::read(path).map_err(|e| format!("{}: {e}", path.display()))?;
    load_dsa_pem_bytes(&data, passphrase)
}

pub fn load_dsa_pem_bytes(data: &[u8], passphrase: &str) -> Result<Option<DsaUserKey>, String> {
    let first = data.split(|b| *b == b'\n').next().unwrap_or_default();
    let first = String::from_utf8_lossy(first);
    if !HEADERS.contains(&first.trim()) {
        return Ok(None);
    }
    let pkey: PKey<Private> = PKey::private_key_from_pem_passphrase(data, passphrase.as_bytes()).map_err(|_| "could not read the private key (wrong passphrase?)".to_string())?;
    if pkey.id() != Id::DSA {
        return Ok(None);
    }
    let key = pkey.dsa().map_err(|e| e.to_string())?;
    if key.p().num_bits() != 1024 || key.q().num_bits() != 160 {
        return Err(WEAK_KEY.into());
    }
    Ok(Some(DsaUserKey { key }))
}

fn put_string(out: &mut Vec<u8>, data: &[u8]) {
    out.extend_from_slice(&(data.len() as u32).to_be_bytes());
    out.extend_from_slice(data);
}

fn put_mpint(out: &mut Vec<u8>, n: &BigNumRef) {
    let mut v = n.to_vec();
    if v.first().is_some_and(|b| b & 0x80 != 0) {
        v.insert(0, 0);
    }
    put_string(out, &v);
}

impl DsaUserKey {
    /// Public key blob: `string "ssh-dss", mpint p, q, g, y`.
    pub fn public_blob(&self) -> Vec<u8> {
        let mut out = Vec::new();
        put_string(&mut out, b"ssh-dss");
        put_mpint(&mut out, self.key.p());
        put_mpint(&mut out, self.key.q());
        put_mpint(&mut out, self.key.g());
        put_mpint(&mut out, self.key.pub_key());
        out
    }

    /// RFC 4253 signature body: r and s as two unsigned 20-byte big-endian integers, over SHA-1.
    pub fn sign(&self, data: &[u8]) -> Result<[u8; 40], String> {
        let pkey = PKey::from_dsa(self.key.clone()).map_err(|e| e.to_string())?;
        let mut signer = openssl::sign::Signer::new(openssl::hash::MessageDigest::sha1(), &pkey).map_err(|e| e.to_string())?;
        let der = signer.sign_oneshot_to_vec(data).map_err(|e| e.to_string())?;
        let sig = openssl::dsa::DsaSig::from_der(&der).map_err(|e| e.to_string())?;
        let mut out = [0u8; 40];
        let r = sig.r().to_vec_padded(20).map_err(|e| e.to_string())?;
        let s = sig.s().to_vec_padded(20).map_err(|e| e.to_string())?;
        out[..20].copy_from_slice(&r);
        out[20..].copy_from_slice(&s);
        Ok(out)
    }

    #[cfg(test)]
    pub fn verify(&self, data: &[u8], sig: &[u8; 40]) -> bool {
        // independent check: rebuild a public-only key and verify the DER form with OpenSSL
        use openssl::bn::BigNum;
        let r = BigNum::from_slice(&sig[..20]).unwrap();
        let s = BigNum::from_slice(&sig[20..]).unwrap();
        let der = openssl::dsa::DsaSig::from_private_components(r, s).unwrap().to_der().unwrap();
        let public = Dsa::from_public_components(self.key.p().to_owned().unwrap(), self.key.q().to_owned().unwrap(), self.key.g().to_owned().unwrap(), self.key.pub_key().to_owned().unwrap()).unwrap();
        let pkey = PKey::from_dsa(public).unwrap();
        let mut v = openssl::sign::Verifier::new(openssl::hash::MessageDigest::sha1(), &pkey).unwrap();
        v.verify_oneshot(&der, data).unwrap_or(false)
    }
}

type SignCb = extern "C" fn(*mut ssh2::libssh2_sys::LIBSSH2_SESSION, *mut *mut c_uchar, *mut usize, *const c_uchar, usize, *mut *mut c_void) -> c_int;

unsafe extern "C" {
    fn libssh2_userauth_publickey(
        session: *mut ssh2::libssh2_sys::LIBSSH2_SESSION,
        username: *const std::ffi::c_char,
        pubkeydata: *const c_uchar,
        pubkeydata_len: usize,
        sign_callback: SignCb,
        abstract_: *mut *mut c_void,
    ) -> c_int;
}

/// Called by libssh2 with the data to sign. Returns the raw r||s; libssh2 wraps it as
/// `string "ssh-dss", string sig` and frees the buffer with its allocator (malloc).
extern "C" fn sign_cb(_s: *mut ssh2::libssh2_sys::LIBSSH2_SESSION, sig: *mut *mut c_uchar, sig_len: *mut usize, data: *const c_uchar, data_len: usize, abstract_: *mut *mut c_void) -> c_int {
    let result = std::panic::catch_unwind(|| unsafe {
        let key = &*(*abstract_ as *const DsaUserKey);
        let data = std::slice::from_raw_parts(data, data_len);
        let Ok(bytes) = key.sign(data) else { return -1 };
        let buf = libc::malloc(bytes.len()) as *mut c_uchar;
        if buf.is_null() {
            return -1;
        }
        std::ptr::copy_nonoverlapping(bytes.as_ptr(), buf, bytes.len());
        *sig = buf;
        *sig_len = bytes.len();
        0
    });
    result.unwrap_or(-1)
}

/// Authenticate `user` with a legacy DSA key on a session in blocking mode.
pub fn userauth(sess: &ssh2::Session, user: &str, key: &DsaUserKey) -> Result<(), String> {
    let blob = key.public_blob();
    let cuser = std::ffi::CString::new(user).map_err(|_| "invalid user name".to_string())?;
    let mut abstract_ = key as *const DsaUserKey as *mut c_void;
    let rc = {
        let mut raw = sess.raw();
        unsafe { libssh2_userauth_publickey(&mut *raw, cuser.as_ptr(), blob.as_ptr(), blob.len(), sign_cb, &mut abstract_) }
    };
    if rc == 0 && sess.authenticated() {
        Ok(())
    } else {
        Err(format!("DSA key was not accepted (libssh2 error {rc})"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn generate(bits: u32) -> Dsa<Private> {
        Dsa::generate(bits).unwrap()
    }

    #[test]
    fn loads_1024_bit_pem_and_signs_in_ssh_format() {
        let dsa = generate(1024);
        let pem = PKey::from_dsa(dsa).unwrap().private_key_to_pem_pkcs8().unwrap();
        let key = load_dsa_pem_bytes(&pem, "").unwrap().expect("dsa key");
        let sig = key.sign(b"session data").unwrap();
        assert!(key.verify(b"session data", &sig));
        assert!(!key.verify(b"other data", &sig));
        // public blob starts with the algorithm name and holds four mpints
        let blob = key.public_blob();
        assert_eq!(&blob[..11], b"\0\0\0\x07ssh-dss");
    }

    #[test]
    fn encrypted_key_needs_its_passphrase() {
        let dsa = generate(1024);
        let pem = dsa.private_key_to_pem_passphrase(openssl::symm::Cipher::aes_128_cbc(), b"pw").unwrap();
        assert!(String::from_utf8_lossy(&pem).starts_with("-----BEGIN DSA PRIVATE KEY-----"));
        assert!(load_dsa_pem_bytes(&pem, "wrong").is_err());
        assert!(load_dsa_pem_bytes(&pem, "pw").unwrap().is_some());
    }

    #[test]
    fn rejects_other_sizes_and_ignores_other_keys() {
        let pem = PKey::from_dsa(generate(2048)).unwrap().private_key_to_pem_pkcs8().unwrap();
        assert_eq!(load_dsa_pem_bytes(&pem, "").err().unwrap(), WEAK_KEY);
        let rsa = PKey::from_rsa(openssl::rsa::Rsa::generate(2048).unwrap()).unwrap().private_key_to_pem_pkcs8().unwrap();
        assert!(load_dsa_pem_bytes(&rsa, "").unwrap().is_none());
        assert!(load_dsa_pem_bytes(b"-----BEGIN OPENSSH PRIVATE KEY-----\n", "").unwrap().is_none());
    }
}
