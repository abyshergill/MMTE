//! SSH host key verification.
//!
//! Before any password or key is offered, the server's host key is checked against
//! `~/.ssh/known_hosts` and the app's own pins (`~/.modern_multi_terminal_emulator/known_hosts`).
//! Pins are per `[host]:port`, so trusting one port says nothing about another.
//!
//! * An unknown host must be approved by the operator ("Verify SSH server"). Without a UI to
//!   ask, the connection fails closed.
//! * A host whose key (or key type) changed is always refused, without a prompt. The operator
//!   has to verify the replacement out of band and remove the old pin.
//! * Two approvals racing each other never overwrite one another: the first pin wins and the
//!   second connection is re-verified against it.

use parking_lot::Mutex;
use std::path::PathBuf;

/// `(host label, key algorithm, SHA256 fingerprint) -> trust?`
pub type Prompt = Box<dyn Fn(&str, &str, &str) -> bool + Send + Sync>;

static PROMPT: Mutex<Option<Prompt>> = Mutex::new(None);
static STORE: Mutex<Option<PathBuf>> = Mutex::new(None);
/// Serialises read-modify-write of the store: two connections verifying at the same time must
/// not overwrite each other's entry.
static STORE_LOCK: Mutex<()> = Mutex::new(());

#[cfg(test)]
thread_local! {
    /// Per-thread answer used by tests instead of the global prompt.
    pub static TEST_ANSWER: std::cell::Cell<Option<bool>> = const { std::cell::Cell::new(None) };
}

/// Install the question shown to the user for unknown hosts. Without one, unknown hosts are refused.
pub fn set_prompt(prompt: Prompt) {
    *PROMPT.lock() = Some(prompt);
}

#[cfg(test)]
thread_local! {
    /// Per-thread store used by policy tests.
    pub static STORE_PATH_OVERRIDE: std::cell::RefCell<Option<PathBuf>> = const { std::cell::RefCell::new(None) };
}

pub fn store_path() -> PathBuf {
    #[cfg(test)]
    if let Some(p) = STORE_PATH_OVERRIDE.with(|c| c.borrow().clone()) {
        return p;
    }
    if let Some(p) = STORE.lock().clone() {
        return p;
    }
    #[cfg(test)]
    {
        std::env::temp_dir().join(format!("mmte_known_hosts_{}", std::process::id()))
    }
    #[cfg(not(test))]
    {
        crate::config::config_dir().join("known_hosts")
    }
}

#[allow(dead_code)]
pub fn set_store_path(path: PathBuf) {
    *STORE.lock() = Some(path);
}

fn label(host: &str, port: u16) -> String {
    format!("[{}]:{}", host.to_lowercase(), port)
}

pub fn base64(data: &[u8]) -> String {
    const T: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(data.len().div_ceil(3) * 4);
    for chunk in data.chunks(3) {
        let b = [chunk[0], *chunk.get(1).unwrap_or(&0), *chunk.get(2).unwrap_or(&0)];
        let n = ((b[0] as u32) << 16) | ((b[1] as u32) << 8) | b[2] as u32;
        out.push(T[(n >> 18) as usize & 63] as char);
        out.push(T[(n >> 12) as usize & 63] as char);
        out.push(if chunk.len() > 1 { T[(n >> 6) as usize & 63] as char } else { '=' });
        out.push(if chunk.len() > 2 { T[n as usize & 63] as char } else { '=' });
    }
    out
}

/// Entries of the app store: `[host]:port keytype base64key`.
fn load_store() -> Vec<(String, String, String)> {
    std::fs::read_to_string(store_path())
        .unwrap_or_default()
        .lines()
        .filter_map(|l| {
            let mut it = l.split_whitespace();
            Some((it.next()?.to_string(), it.next()?.to_string(), it.next()?.to_string()))
        })
        .collect()
}

fn save_store(entries: &[(String, String, String)]) -> Result<(), String> {
    let text: String = entries.iter().map(|(h, t, k)| format!("{h} {t} {k}\n")).collect();
    crate::config::write_private(&store_path(), text.as_bytes()).map_err(|e| format!("could not save the known hosts file: {e}"))
}

/// Remove the recorded key of a host (used by tests and by "forget host").
#[allow(dead_code)]
pub fn forget(host: &str, port: u16) {
    let _guard = STORE_LOCK.lock();
    let l = label(host, port);
    let entries: Vec<_> = load_store().into_iter().filter(|e| e.0 != l).collect();
    let _ = save_store(&entries);
}

#[derive(Debug, PartialEq)]
pub enum Verdict {
    Trusted,
    Unknown,
    Changed,
}

/// Pure decision against the app store.
pub fn check_store(entries: &[(String, String, String)], host: &str, port: u16, key_b64: &str) -> Verdict {
    let l = label(host, port);
    let mine: Vec<_> = entries.iter().filter(|e| e.0 == l).collect();
    if mine.iter().any(|e| e.2 == key_b64) {
        Verdict::Trusted
    } else if mine.is_empty() {
        Verdict::Unknown
    } else {
        Verdict::Changed
    }
}

fn ask(host_label: &str, key_type: &str, fingerprint: &str) -> bool {
    #[cfg(test)]
    {
        if let Some(a) = TEST_ANSWER.with(|c| c.get()) {
            return a;
        }
        // the end-to-end tests run throwaway servers on loopback from worker threads
        if host_label.starts_with("[127.0.0.1]:") {
            return true;
        }
    }
    // fail closed when nobody can be asked
    PROMPT.lock().as_ref().map(|p| p(host_label, key_type, fingerprint)).unwrap_or(false)
}

/// Text of the "Verify SSH server" question.
pub fn first_use_message(host: &str, key_type: &str, fingerprint: &str) -> String {
    format!("First connection to {host}\n\nHost key: {key_type}\n{fingerprint}\n\nCompare this fingerprint with your administrator's copy before trusting it.")
}

/// Host as OpenSSH writes it: `host` on port 22, `[host]:port` otherwise.
pub fn host_label(host: &str, port: u16) -> String {
    if port == 22 { host.to_string() } else { format!("[{host}]:{port}") }
}

pub fn changed_message(host_label: &str) -> String {
    format!("SSH host key changed for {host_label}. Connection blocked. Verify the replacement with your administrator.")
}

pub fn cancelled_message(host_label: &str) -> String {
    format!("SSH host {host_label} was not trusted. Connection cancelled.")
}

/// SSH wire name of a host key type.
pub fn algorithm(kind: ssh2::HostKeyType) -> &'static str {
    match kind {
        ssh2::HostKeyType::Rsa => "ssh-rsa",
        ssh2::HostKeyType::Dss => "ssh-dss",
        ssh2::HostKeyType::Ecdsa256 => "ecdsa-sha2-nistp256",
        ssh2::HostKeyType::Ecdsa384 => "ecdsa-sha2-nistp384",
        ssh2::HostKeyType::Ecdsa521 => "ecdsa-sha2-nistp521",
        ssh2::HostKeyType::Ed25519 => "ssh-ed25519",
        _ => "unknown",
    }
}

/// The policy, independent of SSH: `known` is the verdict from the stores. On approval the pin is
/// added unless a competing approval got there first, in which case the key must match it.
pub fn decide(verdict: Verdict, host: &str, port: u16, key_type: &str, key_b64: &str, fingerprint: &str) -> Result<(), String> {
    let shown = host_label(host, port);
    match verdict {
        Verdict::Trusted => Ok(()),
        Verdict::Changed => Err(changed_message(&shown)),
        Verdict::Unknown => {
            if !ask(&shown, key_type, fingerprint) {
                return Err(cancelled_message(&shown));
            }
            // the question may have been open for a while: re-read under the lock, never replace
            let _guard = STORE_LOCK.lock();
            let mut entries = load_store();
            match check_store(&entries, host, port, key_b64) {
                Verdict::Trusted => Ok(()),
                Verdict::Changed => Err(changed_message(&shown)),
                Verdict::Unknown => {
                    entries.push((label(host, port), key_type.to_string(), key_b64.to_string()));
                    save_store(&entries)
                }
            }
        }
    }
}

/// Verify the host key of a session whose handshake just completed. Must run before authentication.
pub fn verify(sess: &ssh2::Session, host: &str, port: u16) -> Result<(), String> {
    let (key, kind) = sess.host_key().ok_or("the server did not present a host key")?;
    let key_b64 = base64(key);
    let key_type = algorithm(kind);
    // OpenSSH form: `SHA256:` + unpadded base64
    let fingerprint = sess.host_key_hash(ssh2::HashType::Sha256).map(|h| format!("SHA256:{}", base64(h).trim_end_matches('='))).unwrap_or_else(|| "unknown".into());
    let mut verdict = check_store(&load_store(), host, port, &key_b64);
    // the user's OpenSSH file is honoured too (read-only)
    if verdict == Verdict::Unknown && !cfg!(test) {
        if let (Some(home), Ok(mut kh)) = (dirs::home_dir(), sess.known_hosts()) {
            let file = home.join(".ssh").join("known_hosts");
            if file.exists() && kh.read_file(&file, ssh2::KnownHostFileKind::OpenSSH).is_ok() {
                match kh.check_port(host, port, key) {
                    ssh2::CheckResult::Match => verdict = Verdict::Trusted,
                    ssh2::CheckResult::Mismatch => verdict = Verdict::Changed,
                    _ => {}
                }
            }
        }
    }
    decide(verdict, host, port, key_type, &key_b64, &fingerprint)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn base64_matches_reference_vectors() {
        assert_eq!(base64(b""), "");
        assert_eq!(base64(b"f"), "Zg==");
        assert_eq!(base64(b"fo"), "Zm8=");
        assert_eq!(base64(b"foo"), "Zm9v");
        assert_eq!(base64(b"foobar"), "Zm9vYmFy");
    }

    #[test]
    fn store_decisions() {
        let entries = vec![("[10.0.0.1]:22".to_string(), "Rsa".to_string(), "AAAA".to_string())];
        assert_eq!(check_store(&entries, "10.0.0.1", 22, "AAAA"), Verdict::Trusted);
        assert_eq!(check_store(&entries, "10.0.0.1", 22, "BBBB"), Verdict::Changed);
        assert_eq!(check_store(&entries, "10.0.0.1", 2222, "AAAA"), Verdict::Unknown);
        assert_eq!(check_store(&entries, "10.0.0.2", 22, "AAAA"), Verdict::Unknown);
        // host names compare case-insensitively
        let e2 = vec![("[router.lab]:22".to_string(), "Rsa".to_string(), "K".to_string())];
        assert_eq!(check_store(&e2, "Router.LAB", 22, "K"), Verdict::Trusted);
    }

    fn with_store<T>(f: impl FnOnce() -> T) -> T {
        // tests run in parallel: a private store per test
        static N: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
        let path = std::env::temp_dir().join(format!("mmte_trust_{}_{}", std::process::id(), N.fetch_add(1, std::sync::atomic::Ordering::SeqCst)));
        let _ = std::fs::remove_file(&path);
        STORE_PATH_OVERRIDE.with(|c| *c.borrow_mut() = Some(path.clone()));
        let out = f();
        STORE_PATH_OVERRIDE.with(|c| *c.borrow_mut() = None);
        let _ = std::fs::remove_file(&path);
        out
    }

    #[test]
    fn unknown_host_without_a_ui_fails_closed() {
        with_store(|| {
            TEST_ANSWER.with(|c| c.set(None));
            let err = decide(Verdict::Unknown, "10.1.1.1", 22, "ssh-ed25519", "AAAA", "SHA256:x").unwrap_err();
            assert_eq!(err, "SSH host 10.1.1.1 was not trusted. Connection cancelled.");
            assert!(load_store().is_empty());
        })
    }

    #[test]
    fn cancel_and_trust() {
        with_store(|| {
            TEST_ANSWER.with(|c| c.set(Some(false)));
            assert_eq!(decide(Verdict::Unknown, "h", 2222, "ssh-rsa", "K1", "f").unwrap_err(), "SSH host [h]:2222 was not trusted. Connection cancelled.");
            TEST_ANSWER.with(|c| c.set(Some(true)));
            decide(Verdict::Unknown, "h", 2222, "ssh-rsa", "K1", "f").unwrap();
            assert_eq!(check_store(&load_store(), "h", 2222, "K1"), Verdict::Trusted);
            // trust is port specific
            assert_eq!(check_store(&load_store(), "h", 22, "K1"), Verdict::Unknown);
            TEST_ANSWER.with(|c| c.set(None));
        })
    }

    #[test]
    fn changed_key_is_blocked_without_asking() {
        with_store(|| {
            // even a "yes" answer must not matter: the prompt is never shown
            TEST_ANSWER.with(|c| c.set(Some(true)));
            let err = decide(Verdict::Changed, "h", 22, "ssh-rsa", "K2", "f").unwrap_err();
            assert_eq!(err, "SSH host key changed for h. Connection blocked. Verify the replacement with your administrator.");
            TEST_ANSWER.with(|c| c.set(None));
        })
    }

    #[test]
    fn competing_approval_is_not_overwritten() {
        with_store(|| {
            TEST_ANSWER.with(|c| c.set(Some(true)));
            // both connections saw "unknown"; the first approval pins K1
            decide(Verdict::Unknown, "h", 22, "ssh-rsa", "K1", "f").unwrap();
            let err = decide(Verdict::Unknown, "h", 22, "ssh-rsa", "K2", "f").unwrap_err();
            assert!(err.contains("host key changed"), "{err}");
            let pins: Vec<_> = load_store().into_iter().filter(|e| e.0 == "[h]:22").collect();
            assert_eq!(pins.len(), 1);
            assert_eq!(pins[0].2, "K1");
            TEST_ANSWER.with(|c| c.set(None));
        })
    }

    #[test]
    fn prompt_text() {
        assert!(first_use_message("h", "ssh-ed25519", "SHA256:x").starts_with("First connection to h\n\nHost key: ssh-ed25519\nSHA256:x"));
    }
}
