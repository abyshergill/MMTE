//! SSH / Telnet / Serial connections. Each connection runs one worker thread that reads
//! incoming bytes (handed to a callback) and writes whatever arrives on the command channel.

use crossbeam_channel::{unbounded, Sender};
use std::collections::HashSet;
use std::io::{Read, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

#[derive(Clone)]
pub enum ConnSpec {
    /// `identity`: optional private key file and `passphrase` the key's passphrase (never saved);
    /// `term`: TERM sent to the server (xterm / vt100); `gss`: Kerberos requested by an older
    /// profile (not available in this SSH client). `look_for_keys`: also try the agent and the
    /// default keys in ~/.ssh (only used when neither a password nor a key file is given).
    Ssh { host: String, username: String, password: String, port: u16, look_for_keys: bool, identity: String, passphrase: String, term: String, gss: bool },
    Telnet { host: String, port: u16 },
    /// Plain TCP console: no Telnet negotiation and no encryption.
    Raw { host: String, port: u16 },
    Serial { port: String, baud: u32, bytesize: u8, parity: char, stopbits: f32 },
}

/// Debug output never contains the password.
impl std::fmt::Debug for ConnSpec {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            ConnSpec::Ssh { host, username, port, .. } => write!(f, "Ssh {{ host: {host:?}, username: {username:?}, port: {port}, password: <redacted>, passphrase: <redacted> }}"),
            ConnSpec::Telnet { host, port } => write!(f, "Telnet {{ host: {host:?}, port: {port} }}"),
            ConnSpec::Raw { host, port } => write!(f, "Raw {{ host: {host:?}, port: {port} }}"),
            ConnSpec::Serial { port, baud, .. } => write!(f, "Serial {{ port: {port:?}, baud: {baud} }}"),
        }
    }
}

/// Overwrite a secret before dropping it so the old bytes do not linger in the allocation.
pub fn wipe(secret: &mut String) {
    unsafe { secret.as_bytes_mut().fill(0) };
    secret.clear();
}

/// Credentials for one SSH login.
#[derive(Clone, Copy)]
pub struct SshLogin<'a> {
    pub username: &'a str,
    pub password: &'a str,
    /// Private key file (empty: none).
    pub identity: &'a str,
    /// Unlocks `identity`.
    pub passphrase: &'a str,
    /// Try the agent and ~/.ssh default keys when no password and no key file were given.
    pub look_for_keys: bool,
}

impl ConnSpec {
    /// Forget the password and key passphrase (called when the connection ends).
    pub fn clear_secret(&mut self) {
        if let ConnSpec::Ssh { password, passphrase, .. } = self {
            wipe(password);
            wipe(passphrase);
        }
    }

    pub fn kind(&self) -> &'static str {
        match self {
            ConnSpec::Ssh { .. } => "SSH",
            ConnSpec::Telnet { .. } => "Telnet",
            ConnSpec::Raw { .. } => "Raw TCP",
            ConnSpec::Serial { .. } => "Serial",
        }
    }
    /// Label shown in the UI, e.g. `SSH 10.0.0.1`.
    pub fn label(&self) -> String {
        match self {
            ConnSpec::Ssh { host, .. } => format!("SSH {host}"),
            ConnSpec::Telnet { host, .. } => format!("Telnet {host}"),
            ConnSpec::Raw { host, port } => format!("Raw TCP {host}:{port}"),
            ConnSpec::Serial { port, baud, .. } => format!("Serial {port} @ {baud}"),
        }
    }
    /// A commented Tera Term `connect` line for `.ttl` macros.
    pub fn ttl_hint(&self) -> String {
        match self {
            ConnSpec::Ssh { host, username, port, .. } => format!("connect '{host} /ssh /user={username} /passwd=PASSWORD /port={port}'"),
            ConnSpec::Telnet { host, port } => format!("connect '{host} /telnet /port={port}'"),
            ConnSpec::Raw { host, port } => format!("(raw TCP {host}:{port}: connect the terminal before replaying)"),
            ConnSpec::Serial { port, baud, .. } => format!("(serial {port} @ {baud}: connect the terminal before replaying)"),
        }
    }

    /// A commented `connect_*` line for macro scripts.
    pub fn connect_hint(&self) -> String {
        match self {
            ConnSpec::Ssh { host, username, port, .. } => format!(
                "connect_ssh({}, {}, input('SSH password for {}@{}'), port={})",
                crate::macrorec::py_repr(host),
                crate::macrorec::py_repr(username),
                username,
                host,
                port
            ),
            ConnSpec::Telnet { host, port } => format!("connect_telnet({}, port={})", crate::macrorec::py_repr(host), port),
            // scripts cannot open raw TCP; connect the terminal first
            ConnSpec::Raw { .. } => String::new(),
            ConnSpec::Serial { port, baud, .. } => format!("connect_serial({}, {})", crate::macrorec::py_repr(port), baud),
        }
    }
}

pub enum Cmd {
    Data(Vec<u8>),
    Resize(u16, u16),
    Close,
}

/// Handle used by the rest of the app to talk to a running connection.
pub struct Conn {
    pub spec: ConnSpec,
    tx: Sender<Cmd>,
    pub alive: Arc<AtomicBool>,
}

impl Conn {
    pub fn send(&self, data: &[u8]) -> Result<(), String> {
        if !self.alive.load(Ordering::SeqCst) {
            return Err("connection is closed".into());
        }
        self.tx.send(Cmd::Data(data.to_vec())).map_err(|_| "connection is closed".to_string())
    }
    pub fn resize(&self, cols: u16, rows: u16) {
        let _ = self.tx.send(Cmd::Resize(cols, rows));
    }
    pub fn close(&self) {
        let _ = self.tx.send(Cmd::Close);
    }
}

/// Receives everything a connection produces.
pub trait Sink: Send + Sync + 'static {
    fn bytes(&self, data: &[u8]);
    fn message(&self, text: &str);
    fn closed(&self);
}

pub fn connect(spec: ConnSpec, sink: Arc<dyn Sink>, cols: u16, rows: u16) -> Result<Conn, String> {
    let (tx, rx) = unbounded::<Cmd>();
    let alive = Arc::new(AtomicBool::new(true));
    match spec.clone() {
        ConnSpec::Ssh { host, username, password, port, look_for_keys, identity, passphrase, term, gss } => {
            if gss {
                // libssh2 has no GSSAPI: say so before any network traffic
                return Err("Kerberos is unavailable in this SSH client. To use a password or key, clear Kerberos in the SSH profile.".into());
            }
            sink.message(&format!("\r\n[SSH connecting to {host}:{port} as {username}]\r\n"));
            let (sess, mut channel) = ssh_open(&host, port, SshLogin { username: &username, password: &password, identity: &identity, passphrase: &passphrase, look_for_keys }, &term, cols, rows)?;
            sink.message("\r\n[SSH connected with interactive PTY]\r\n");
            let alive2 = alive.clone();
            std::thread::spawn(move || {
                let _keep = sess;
                let mut buf = [0u8; 8192];
                let mut pending: Vec<u8> = Vec::new();
                'outer: loop {
                    // incoming
                    match channel.read(&mut buf) {
                        Ok(0) => {
                            if channel.eof() {
                                break;
                            }
                        }
                        Ok(n) => sink.bytes(&buf[..n]),
                        Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {}
                        Err(e) => {
                            sink.message(&format!("\r\n[SSH read error: {e}]\r\n"));
                            break;
                        }
                    }
                    if channel.eof() {
                        break;
                    }
                    // stderr is merged into the pty, nothing to do
                    // commands
                    while let Ok(cmd) = rx.try_recv() {
                        match cmd {
                            Cmd::Data(d) => pending.extend_from_slice(&d),
                            Cmd::Resize(c, r) => {
                                let _ = channel.request_pty_size(c.max(20) as u32, r.max(5) as u32, None, None);
                            }
                            Cmd::Close => break 'outer,
                        }
                    }
                    if !pending.is_empty() {
                        match channel.write(&pending) {
                            Ok(n) => {
                                pending.drain(..n);
                                let _ = channel.flush();
                            }
                            Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {}
                            Err(e) => {
                                sink.message(&format!("\r\n[SSH write error: {e}]\r\n"));
                                break;
                            }
                        }
                    }
                    std::thread::sleep(Duration::from_millis(8));
                }
                let _ = channel.close();
                alive2.store(false, Ordering::SeqCst);
                sink.message("\r\n[SSH session closed]\r\n");
                sink.closed();
            });
        }
        ConnSpec::Telnet { host, port } => tcp_session(&host, port, true, sink, rx, alive.clone(), cols, rows)?,
        ConnSpec::Raw { host, port } => tcp_session(&host, port, false, sink, rx, alive.clone(), cols, rows)?,
        ConnSpec::Serial { port, baud, bytesize, parity, stopbits } => {
            let data_bits = match bytesize {
                5 => serialport::DataBits::Five,
                6 => serialport::DataBits::Six,
                7 => serialport::DataBits::Seven,
                _ => serialport::DataBits::Eight,
            };
            let par = match parity.to_ascii_uppercase() {
                'E' => serialport::Parity::Even,
                'O' => serialport::Parity::Odd,
                _ => serialport::Parity::None,
            };
            let stop = if stopbits >= 2.0 { serialport::StopBits::Two } else { serialport::StopBits::One };
            let mut sp = serialport::new(&port, baud)
                .data_bits(data_bits)
                .parity(par)
                .stop_bits(stop)
                .timeout(Duration::from_millis(20))
                .open()
                .map_err(|e| e.to_string())?;
            sink.message(&format!("[Serial connected: {port} @ {baud}]\r\n"));
            let alive2 = alive.clone();
            std::thread::spawn(move || {
                let mut buf = [0u8; 4096];
                'outer: loop {
                    match sp.read(&mut buf) {
                        Ok(0) => {}
                        Ok(n) => sink.bytes(&buf[..n]),
                        Err(e) if matches!(e.kind(), std::io::ErrorKind::TimedOut | std::io::ErrorKind::WouldBlock) => {}
                        Err(e) => {
                            sink.message(&format!("\r\n[Serial read error: {e}]\r\n"));
                            break;
                        }
                    }
                    while let Ok(cmd) = rx.try_recv() {
                        match cmd {
                            Cmd::Data(d) => {
                                if sp.write_all(&d).is_err() {
                                    break 'outer;
                                }
                                let _ = sp.flush();
                            }
                            Cmd::Resize(..) => {}
                            Cmd::Close => break 'outer,
                        }
                    }
                }
                alive2.store(false, Ordering::SeqCst);
                sink.message("\r\n[Serial session closed]\r\n");
                sink.closed();
            });
        }
    }
    Ok(Conn { spec, tx, alive })
}

/// Telnet (`telnet = true`) or a raw TCP console. Telnet strips IAC negotiation and reports the
/// window size when the server asks for it (NAWS); raw TCP passes bytes through unchanged.
#[allow(clippy::too_many_arguments)]
fn tcp_session(host: &str, port: u16, telnet: bool, sink: Arc<dyn Sink>, rx: crossbeam_channel::Receiver<Cmd>, alive: Arc<AtomicBool>, cols: u16, rows: u16) -> Result<(), String> {
    let label = if telnet { "Telnet" } else { "Raw TCP" };
    let addr = (host, port).to_socket_addrs().map_err(|e| e.to_string())?.next().ok_or("host not found")?;
    let stream = TcpStream::connect_timeout(&addr, Duration::from_secs(10)).map_err(|e| e.to_string())?;
    stream.set_read_timeout(Some(Duration::from_millis(15))).ok();
    stream.set_nodelay(true).ok();
    sink.message(&format!("[{label} connected to {host}:{port}]\r\n"));
    std::thread::spawn(move || {
        let mut stream = stream;
        let mut proto = TelnetProtocol::with_size(cols, rows);
        let mut buf = [0u8; 4096];
        'outer: loop {
            match stream.read(&mut buf) {
                Ok(0) => break,
                Ok(n) => {
                    let payload = if telnet {
                        let (payload, replies) = proto.feed(&buf[..n]);
                        if !replies.is_empty() {
                            let _ = stream.write_all(&replies);
                        }
                        payload
                    } else {
                        buf[..n].to_vec()
                    };
                    if !payload.is_empty() {
                        sink.bytes(&payload);
                    }
                }
                Err(e) if matches!(e.kind(), std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut) => {}
                Err(e) => {
                    sink.message(&format!("\r\n[{label} read error: {e}]\r\n"));
                    break;
                }
            }
            while let Ok(cmd) = rx.try_recv() {
                match cmd {
                    Cmd::Data(d) => {
                        let bytes = if telnet { TelnetProtocol::escape(&d) } else { d };
                        if stream.write_all(&bytes).is_err() {
                            break 'outer;
                        }
                    }
                    Cmd::Resize(c, r) => {
                        if let Some(update) = proto.resize(c, r) {
                            if telnet && stream.write_all(&update).is_err() {
                                break 'outer;
                            }
                        }
                    }
                    Cmd::Close => break 'outer,
                }
            }
        }
        let _ = stream.shutdown(std::net::Shutdown::Both);
        alive.store(false, Ordering::SeqCst);
        sink.message(&format!("\r\n[{label} session closed]\r\n"));
        sink.closed();
    });
    Ok(())
}

/// Open an SSH session with an interactive shell on a PTY (non-blocking afterwards).
fn ssh_open(host: &str, port: u16, login: SshLogin<'_>, term: &str, cols: u16, rows: u16) -> Result<(ssh2::Session, ssh2::Channel), String> {
    let sess = ssh_session(host, port, login)?;
    let mut channel = sess.channel_session().map_err(|e| e.to_string())?;
    let term = if term.trim().is_empty() { "xterm" } else { term.trim() };
    channel
        .request_pty(term, None, Some((cols.max(20) as u32, rows.max(5) as u32, 0, 0)))
        .map_err(|e| e.to_string())?;
    channel.shell().map_err(|e| e.to_string())?;
    sess.set_blocking(false);
    Ok((sess, channel))
}

/// Authenticated blocking SSH session (also used for SFTP).
pub fn ssh_session(host: &str, port: u16, login: SshLogin<'_>) -> Result<ssh2::Session, String> {
    let addr = (host, port).to_socket_addrs().map_err(|e| format!("{host}: {e}"))?.next().ok_or("host not found")?;
    let tcp = TcpStream::connect_timeout(&addr, Duration::from_secs(15)).map_err(|e| e.to_string())?;
    ssh_session_over(tcp, host, port, login)
}

/// `~/` at the start of a key path means the home folder.
pub fn expand_home(path: &str) -> std::path::PathBuf {
    match (path.strip_prefix("~/"), dirs::home_dir()) {
        (Some(rest), Some(home)) => home.join(rest),
        _ => std::path::PathBuf::from(path),
    }
}

/// Same as [`ssh_session`] but over an already connected stream (used for jump hops).
/// `host` / `port` name the real server (not the loopback tunnel end) so its host key can be verified.
pub fn ssh_session_over(tcp: TcpStream, host: &str, port: u16, login: SshLogin<'_>) -> Result<ssh2::Session, String> {
    let SshLogin { username, password, identity, passphrase, look_for_keys } = login;
    tcp.set_nodelay(true).ok();
    let mut sess = ssh2::Session::new().map_err(|e| e.to_string())?;
    sess.set_tcp_stream(tcp);
    sess.set_timeout(15_000);
    sess.handshake().map_err(|e| e.to_string())?;
    // never offer a password or key to a server whose identity has not been checked
    crate::hostkeys::verify(&sess, host, port)?;
    let user = if username.is_empty() { std::env::var("USER").unwrap_or_default() } else { username.to_string() };
    let mut last_err = String::from("authentication failed");
    // 1. the key file chosen in the profile, unlocked by its own passphrase
    let identity = identity.trim();
    if !identity.is_empty() {
        let key = expand_home(identity);
        if !key.is_file() {
            return Err(format!("SSH key file not found: {}", key.display()));
        }
        match crate::dsa::load_dsa_pem(&key, passphrase)? {
            // legacy ssh-dss key: libssh2 has no DSA, so it is signed here
            Some(dsa) => {
                if let Err(e) = crate::dsa::userauth(&sess, &user, &dsa) {
                    last_err = format!("key {}: {e}", key.display());
                }
            }
            None => {
                let pass = if passphrase.is_empty() { None } else { Some(passphrase) };
                if let Err(e) = sess.userauth_pubkey_file(&user, None, &key, pass) {
                    last_err = format!("key {}: {e}", key.display());
                }
            }
        }
    }
    // 2. the password
    if !sess.authenticated() && !password.is_empty() {
        match sess.userauth_password(&user, password) {
            Ok(()) => {}
            Err(e) => last_err = e.to_string(),
        }
        if !sess.authenticated() {
            // keyboard-interactive is what many servers (and some devices) expect
            struct P(String);
            impl ssh2::KeyboardInteractivePrompt for P {
                fn prompt(&mut self, _u: &str, _i: &str, prompts: &[ssh2::Prompt<'_>]) -> Vec<String> {
                    // only hidden-input prompts get the password; anything echoed (user name,
                    // one-time code ...) is not a password prompt and must not receive it
                    prompts.iter().map(|p| if p.echo { String::new() } else { self.0.clone() }).collect()
                }
            }
            if sess.userauth_keyboard_interactive(&user, &mut P(password.to_string())).is_ok() {}
        }
    }
    // 3. agent and default keys, only when the user gave neither a password nor a key
    if !sess.authenticated() && look_for_keys && password.is_empty() && identity.is_empty() {
        if sess.userauth_agent(&user).is_ok() && sess.authenticated() {
            // agent worked
        } else if let Some(home) = dirs::home_dir() {
            for name in ["id_ed25519", "id_rsa", "id_ecdsa"] {
                let key = home.join(".ssh").join(name);
                if key.exists() && sess.userauth_pubkey_file(&user, None, &key, None).is_ok() && sess.authenticated() {
                    break;
                }
            }
        }
    }
    if !sess.authenticated() {
        return Err(format!("SSH authentication failed for {user}@{host}: {last_err}"));
    }
    sess.set_timeout(0);
    Ok(sess)
}

/// Check the key file chosen in the SSH dialog: a readable private key, not the `.pub` half.
pub fn check_private_key_file(path: &str) -> Result<(), String> {
    const MSG: &str = "Select a readable private key file, not a .pub file.";
    let path = path.trim();
    if path.is_empty() || path.to_ascii_lowercase().ends_with(".pub") {
        return Err(MSG.into());
    }
    let p = expand_home(path);
    if !p.is_file() || std::fs::File::open(&p).is_err() {
        return Err(MSG.into());
    }
    Ok(())
}

// ----------------------------------------------------------------------------------------
// Telnet IAC handling (port of TelnetProtocol)
// ----------------------------------------------------------------------------------------

const IAC: u8 = 255;
const DONT: u8 = 254;
const DO: u8 = 253;
const WONT: u8 = 252;
const WILL: u8 = 251;
const SB: u8 = 250;
const SE: u8 = 240;
const OPT_ECHO: u8 = 1;
const OPT_SGA: u8 = 3;
const OPT_NAWS: u8 = 31;

#[derive(Default, Clone, Copy, PartialEq)]
enum TState {
    #[default]
    Data,
    Iac,
    Option,
    Sub,
    SubIac,
}

#[derive(Default)]
pub struct TelnetProtocol {
    /// Window size to report (NAWS, RFC 1073) and whether the server asked for it.
    size: Option<(u16, u16)>,
    pub naws_enabled: bool,
    state: TState,
    cmd: u8,
    answered: HashSet<(u8, u8)>,
}

impl TelnetProtocol {
    /// Returns `(payload, replies)`: application bytes with protocol commands removed, and the
    /// negotiation answers that must be sent back.
    pub fn feed(&mut self, data: &[u8]) -> (Vec<u8>, Vec<u8>) {
        let mut out = Vec::new();
        let mut replies = Vec::new();
        for &b in data {
            match self.state {
                TState::Data => {
                    if b == IAC {
                        self.state = TState::Iac
                    } else {
                        out.push(b)
                    }
                }
                TState::Iac => {
                    if b == IAC {
                        out.push(IAC);
                        self.state = TState::Data;
                    } else if matches!(b, WILL | WONT | DO | DONT) {
                        self.cmd = b;
                        self.state = TState::Option;
                    } else if b == SB {
                        self.state = TState::Sub;
                    } else {
                        self.state = TState::Data;
                    }
                }
                TState::Option => {
                    replies.extend(self.negotiate(self.cmd, b));
                    self.state = TState::Data;
                }
                TState::Sub => {
                    if b == IAC {
                        self.state = TState::SubIac
                    }
                }
                TState::SubIac => self.state = if b == SE { TState::Data } else { TState::Sub },
            }
        }
        (out, replies)
    }

    /// A protocol that reports `cols` x `rows` when the server asks for the window size.
    pub fn with_size(cols: u16, rows: u16) -> Self {
        Self { size: Some((cols, rows)), ..Default::default() }
    }

    /// Remember a new size; returns the bytes to send when NAWS is active.
    pub fn resize(&mut self, cols: u16, rows: u16) -> Option<Vec<u8>> {
        let size = (cols.max(20), rows.max(5));
        self.size = Some(size);
        self.naws_enabled.then(|| Self::naws(size.0, size.1))
    }

    /// `IAC SB NAWS <width> <height> IAC SE` (16-bit big endian, IAC bytes doubled).
    pub fn naws(cols: u16, rows: u16) -> Vec<u8> {
        let mut out = vec![IAC, SB, OPT_NAWS];
        out.extend(Self::escape(&[(cols >> 8) as u8, cols as u8, (rows >> 8) as u8, rows as u8]));
        out.extend([IAC, SE]);
        out
    }

    fn negotiate(&mut self, cmd: u8, option: u8) -> Vec<u8> {
        if self.answered.contains(&(cmd, option)) || matches!(cmd, WONT | DONT) {
            return vec![];
        }
        self.answered.insert((cmd, option));
        if cmd == DO && option == OPT_NAWS {
            if let Some((c, r)) = self.size {
                self.naws_enabled = true;
                let mut out = vec![IAC, WILL, OPT_NAWS];
                out.extend(Self::naws(c, r));
                return out;
            }
        }
        if cmd == WILL {
            vec![IAC, if option == OPT_ECHO || option == OPT_SGA { DO } else { DONT }, option]
        } else {
            vec![IAC, WONT, option]
        }
    }

    pub fn escape(data: &[u8]) -> Vec<u8> {
        let mut out = Vec::with_capacity(data.len());
        for &b in data {
            out.push(b);
            if b == IAC {
                out.push(IAC);
            }
        }
        out
    }
}

/// Friendly serial port names, e.g. `/dev/cu.usbserial-1410 (USB Serial)`.
pub fn list_serial_ports() -> Vec<(String, String)> {
    serialport::available_ports()
        .unwrap_or_default()
        .into_iter()
        .map(|p| {
            let desc = match &p.port_type {
                serialport::SerialPortType::UsbPort(u) => {
                    u.product.clone().map(|pr| format!("{pr} ({})", p.port_name)).unwrap_or_else(|| p.port_name.clone())
                }
                _ => p.port_name.clone(),
            };
            (p.port_name, desc)
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn telnet_strips_iac() {
        let mut p = TelnetProtocol::default();
        let (out, replies) = p.feed(&[b'h', IAC, WILL, OPT_ECHO, b'i', IAC, DO, 31, IAC, IAC]);
        assert_eq!(out, vec![b'h', b'i', IAC]);
        assert_eq!(replies, vec![IAC, DO, OPT_ECHO, IAC, WONT, 31]);
    }

    #[test]
    fn telnet_split_sequence() {
        let mut p = TelnetProtocol::default();
        let (a, _) = p.feed(&[b'a', IAC]);
        let (b, _) = p.feed(&[WILL, 24, b'b']);
        assert_eq!([a, b].concat(), b"ab".to_vec());
    }

    #[test]
    fn telnet_reports_window_size_when_asked() {
        let mut p = TelnetProtocol::with_size(100, 30);
        let (payload, replies) = p.feed(&[IAC, DO, OPT_NAWS, b'o', b'k']);
        assert_eq!(payload, b"ok".to_vec());
        assert_eq!(replies, vec![IAC, WILL, OPT_NAWS, IAC, SB, OPT_NAWS, 0, 100, 0, 30, IAC, SE]);
        assert!(p.naws_enabled);
        assert_eq!(p.resize(132, 50), Some(TelnetProtocol::naws(132, 50)));
        // 255 is doubled inside the sub-negotiation
        assert_eq!(TelnetProtocol::naws(255, 24), vec![IAC, SB, OPT_NAWS, 0, IAC, IAC, 0, 24, IAC, SE]);
        // without a size (or before the server asks) nothing is sent
        let mut q = TelnetProtocol::default();
        assert_eq!(q.feed(&[IAC, DO, OPT_NAWS]).1, vec![IAC, WONT, OPT_NAWS]);
        assert_eq!(TelnetProtocol::with_size(80, 24).resize(90, 30), None);
    }

    #[test]
    fn telnet_escape() {
        assert_eq!(TelnetProtocol::escape(&[1, IAC, 2]), vec![1, IAC, IAC, 2]);
    }
}
