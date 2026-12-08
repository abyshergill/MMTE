//! SFTP client with jump-host (hop) chains (port of core/sftp_hops.py).
//!
//! A hop beyond the first is reached by tunnelling a `direct-tcpip` channel through a *dedicated*
//! SSH session to the previous hop and bridging it to a loopback listener. The SSH session used
//! for SFTP then connects to that listener like any other TCP host.

use crate::conn::{ssh_session, ssh_session_over, SshLogin};
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

#[derive(Clone)]
pub struct HopSpec {
    pub host: String,
    pub port: u16,
    pub username: String,
    pub password: String,
    /// Optional private key file (the terminal's SSH key, so SFTP logs in the same way).
    pub identity: String,
    /// Unlocks `identity`; never saved.
    pub passphrase: String,
}

impl std::fmt::Debug for HopSpec {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "HopSpec {{ host: {:?}, port: {}, username: {:?}, password: <redacted>, passphrase: <redacted> }}", self.host, self.port, self.username)
    }
}

impl HopSpec {
    fn login(&self) -> SshLogin<'_> {
        SshLogin { username: &self.username, password: &self.password, identity: &self.identity, passphrase: &self.passphrase, look_for_keys: true }
    }

    pub fn label(&self) -> String {
        if self.username.is_empty() { self.host.clone() } else { format!("{}@{}", self.username, self.host) }
    }
}

#[derive(Clone, Debug, Default)]
pub struct Entry {
    pub name: String,
    pub is_dir: bool,
    /// `None`: the server did not report it.
    pub size: Option<u64>,
    /// The entry itself is a symbolic link (`is_dir` then describes its target).
    pub is_link: bool,
    /// Full `st_mode` (type and permission bits).
    pub perm: Option<u32>,
    /// Modification time, seconds since the Unix epoch.
    pub mtime: Option<u64>,
}

/// `ls -l` style mode string, like Python's `stat.filemode`.
pub fn filemode(mode: u32) -> String {
    let kind = match mode & 0o170000 {
        0o120000 => 'l',
        0o140000 => 's',
        0o100000 => '-',
        0o060000 => 'b',
        0o040000 => 'd',
        0o020000 => 'c',
        0o010000 => 'p',
        _ => '-',
    };
    let bit = |m: u32, c: char| if mode & m != 0 { c } else { '-' };
    let special = |x: u32, s: u32, on: char, off: char| match (mode & x != 0, mode & s != 0) {
        (true, true) => on,
        (false, true) => off,
        (true, false) => 'x',
        (false, false) => '-',
    };
    let mut out = String::with_capacity(10);
    out.push(kind);
    out.push(bit(0o400, 'r'));
    out.push(bit(0o200, 'w'));
    out.push(special(0o100, 0o4000, 's', 'S'));
    out.push(bit(0o040, 'r'));
    out.push(bit(0o020, 'w'));
    out.push(special(0o010, 0o2000, 's', 'S'));
    out.push(bit(0o004, 'r'));
    out.push(bit(0o002, 'w'));
    out.push(special(0o001, 0o1000, 't', 'T'));
    out
}

/// `1234567` -> `1,234,567`.
pub fn thousands(n: u64) -> String {
    let digits = n.to_string();
    let mut out = String::new();
    for (i, c) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(c);
    }
    out
}

/// Table cells for one entry: name, permissions, size (bytes), modified (local time).
/// Missing attributes show as an em dash.
pub fn describe(e: &Entry) -> [String; 4] {
    use chrono::TimeZone;
    let dash = || "\u{2014}".to_string();
    let modified = e
        .mtime
        .and_then(|t| chrono::Local.timestamp_opt(t as i64, 0).single())
        .map(|d| d.format("%Y-%m-%d %H:%M:%S").to_string())
        .unwrap_or_else(dash);
    [e.name.clone(), e.perm.map(filemode).unwrap_or_else(dash), e.size.map(thousands).unwrap_or_else(dash), modified]
}

/// Size filter choices: label and `[low, high)` bounds in bytes.
pub const SIZE_FILTERS: [(&str, Option<u64>, Option<u64>); 5] = [
    ("Any size", None, None),
    ("Under 1 KiB", None, Some(1024)),
    ("1 KiB to <1 MiB", Some(1024), Some(1 << 20)),
    ("1 MiB to <100 MiB", Some(1 << 20), Some(100 << 20)),
    ("100 MiB or more", Some(100 << 20), None),
];

/// Date filter choices: label and the number of days back.
pub const DATE_FILTERS: [(&str, Option<u64>); 4] = [("Any date", None), ("Last 24 hours", Some(1)), ("Last 7 days", Some(7)), ("Last 30 days", Some(30))];

/// Does `e` pass the filters? A filter that is set fails entries missing that attribute.
pub fn matches(e: &Entry, name: &str, size: (Option<u64>, Option<u64>), days: Option<u64>, now: u64) -> bool {
    let (low, high) = size;
    e.name.to_lowercase().contains(&name.to_lowercase())
        && low.is_none_or(|l| e.size.is_some_and(|s| s >= l))
        && high.is_none_or(|h| e.size.is_some_and(|s| s < h))
        && days.is_none_or(|d| e.mtime.is_some_and(|m| now.saturating_sub(d * 86_400) <= m && m <= now))
}

#[derive(Clone, Copy, Debug, PartialEq, Default)]
pub enum SortColumn {
    #[default]
    Name,
    Permissions,
    Size,
    Modified,
}

/// Sort like the Python browser: text columns case-insensitively, size / date numerically
/// with unknown values first.
pub fn sort_entries(entries: &mut [Entry], column: SortColumn, ascending: bool) {
    entries.sort_by(|a, b| {
        let o = match column {
            SortColumn::Name => a.name.to_lowercase().cmp(&b.name.to_lowercase()),
            SortColumn::Permissions => describe(a)[1].to_lowercase().cmp(&describe(b)[1].to_lowercase()),
            // folders have no file size: they sort with the unknown sizes
            SortColumn::Size => a.size.filter(|_| !a.is_dir).cmp(&b.size.filter(|_| !b.is_dir)),
            SortColumn::Modified => a.mtime.cmp(&b.mtime),
        };
        if ascending { o } else { o.reverse() }
    });
}

/// Recursion limit for folder transfers and deletes.
const MAX_DEPTH: usize = 64;
/// Largest file read into memory in one go (editor, downloads).
pub const MAX_FILE_BYTES: u64 = 512 * 1024 * 1024;

/// A name from the server is used as one path component only: nothing that could climb out of
/// the destination folder.
pub fn safe_name(name: &str) -> bool {
    !name.is_empty() && name != "." && name != ".." && !name.contains('/') && !name.contains('\\') && !name.contains('\0')
}

struct Hop {
    label: String,
    spec: HopSpec,
    sftp: ssh2::Sftp,
    _sess: ssh2::Session,
}

pub struct SftpClient {
    hops: Vec<Hop>,
    pub active: usize,
}

/// Open an authenticated SSH session to the last hop of `chain`.
fn connect_chain(chain: &[HopSpec]) -> Result<ssh2::Session, String> {
    let last = chain.last().ok_or("no hops")?;
    if chain.len() == 1 {
        return ssh_session(&last.host, last.port, last.login());
    }
    // dedicated session to the previous hop, used only to carry this tunnel
    let tunnel_sess = connect_chain(&chain[..chain.len() - 1])?;
    let listener = TcpListener::bind("127.0.0.1:0").map_err(|e| e.to_string())?;
    let local_port = listener.local_addr().map_err(|e| e.to_string())?.port();
    let channel = tunnel_sess.channel_direct_tcpip(&last.host, last.port, Some(("127.0.0.1", 0))).map_err(|e| format!("tunnel to {}: {e}", last.host))?;
    std::thread::spawn(move || {
        let Ok((stream, _)) = listener.accept() else { return };
        pump(tunnel_sess, channel, stream);
    });
    let tcp = TcpStream::connect(("127.0.0.1", local_port)).map_err(|e| e.to_string())?;
    ssh_session_over(tcp, &last.host, last.port, last.login())
}

/// Copy bytes both ways between a TCP stream and an SSH channel until either side closes.
fn pump(sess: ssh2::Session, mut channel: ssh2::Channel, mut stream: TcpStream) {
    sess.set_blocking(false);
    stream.set_read_timeout(Some(Duration::from_millis(2))).ok();
    let mut buf = [0u8; 16 * 1024];
    let mut to_chan: Vec<u8> = Vec::new();
    let mut to_tcp: Vec<u8> = Vec::new();
    loop {
        let mut idle = true;
        match stream.read(&mut buf) {
            Ok(0) => break,
            Ok(n) => {
                to_chan.extend_from_slice(&buf[..n]);
                idle = false;
            }
            Err(e) if matches!(e.kind(), std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut) => {}
            Err(_) => break,
        }
        if !to_chan.is_empty() {
            match channel.write(&to_chan) {
                Ok(n) => {
                    to_chan.drain(..n);
                    idle = false;
                }
                Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {}
                Err(_) => break,
            }
        }
        match channel.read(&mut buf) {
            Ok(0) => {
                if channel.eof() {
                    break;
                }
            }
            Ok(n) => {
                to_tcp.extend_from_slice(&buf[..n]);
                idle = false;
            }
            Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {}
            Err(_) => break,
        }
        if !to_tcp.is_empty() {
            stream.set_write_timeout(Some(Duration::from_secs(5))).ok();
            if stream.write_all(&to_tcp).is_err() {
                break;
            }
            to_tcp.clear();
        }
        if idle {
            std::thread::sleep(Duration::from_millis(2));
        }
    }
    let _ = channel.close();
}

impl SftpClient {
    pub fn open(first: HopSpec) -> Result<Self, String> {
        let sess = connect_chain(std::slice::from_ref(&first))?;
        let sftp = sess.sftp().map_err(|e| e.to_string())?;
        Ok(Self { hops: vec![Hop { label: format!("Hop 1: {}", first.label()), spec: first, sftp, _sess: sess }], active: 0 })
    }

    pub fn labels(&self) -> Vec<String> {
        self.hops.iter().map(|h| h.label.clone()).collect()
    }

    pub fn add_hop(&mut self, spec: HopSpec) -> Result<(), String> {
        let mut chain: Vec<HopSpec> = self.hops.iter().map(|h| h.spec.clone()).collect();
        chain.push(spec.clone());
        let sess = connect_chain(&chain)?;
        let sftp = sess.sftp().map_err(|e| e.to_string())?;
        let label = format!("Hop {}: {}", self.hops.len() + 1, spec.label());
        self.hops.push(Hop { label, spec, sftp, _sess: sess });
        self.active = self.hops.len() - 1;
        Ok(())
    }

    pub fn remove_last_hop(&mut self) {
        if self.hops.len() > 1 {
            self.hops.pop();
            self.active = self.hops.len() - 1;
        }
    }

    pub fn select_hop(&mut self, i: usize) {
        if i < self.hops.len() {
            self.active = i;
        }
    }

    fn sftp(&self) -> &ssh2::Sftp {
        &self.hops[self.active].sftp
    }

    /// The SSH session of the active hop. Background jobs (paged listing, search, disk usage) open
    /// their own channels on it, so they can be cancelled without disturbing the browser.
    pub fn session(&self) -> ssh2::Session {
        self.hops[self.active]._sess.clone()
    }

    pub fn label(&self) -> String {
        self.hops[self.active].label.split(": ").nth(1).unwrap_or("SFTP").to_string()
    }

    pub fn realpath(&self, p: &str) -> Result<String, String> {
        self.sftp().realpath(Path::new(p)).map(|p| p.to_string_lossy().to_string()).map_err(|e| e.to_string())
    }

    pub fn list(&self, path: &str) -> Result<Vec<Entry>, String> {
        let items = self.sftp().readdir(Path::new(path)).map_err(|e| e.to_string())?;
        let mut out: Vec<Entry> = items
            .into_iter()
            .filter_map(|(p, st)| {
                let name = p.file_name()?.to_string_lossy().to_string();
                if name == "." || name == ".." {
                    return None;
                }
                // symlinks to directories count as directories
                let mut is_dir = st.is_dir();
                let is_link = st.file_type().is_symlink();
                if is_link {
                    if let Ok(real) = self.sftp().stat(&p) {
                        is_dir = real.is_dir();
                    }
                }
                Some(Entry { name, is_dir, size: st.size, is_link, perm: st.perm, mtime: st.mtime })
            })
            .collect();
        out.sort_by(|a, b| b.is_dir.cmp(&a.is_dir).then(a.name.to_lowercase().cmp(&b.name.to_lowercase())));
        Ok(out)
    }

    #[allow(dead_code)]
    pub fn is_dir(&self, path: &str) -> bool {
        self.sftp().stat(Path::new(path)).map(|s| s.is_dir()).unwrap_or(false)
    }

    pub fn exists(&self, path: &str) -> bool {
        self.sftp().stat(Path::new(path)).is_ok()
    }

    pub fn mkdir(&self, path: &str) -> Result<(), String> {
        self.sftp().mkdir(Path::new(path), 0o755).map_err(|e| e.to_string())
    }

    #[allow(dead_code)]
    pub fn rename(&self, from: &str, to: &str) -> Result<(), String> {
        self.sftp().rename(Path::new(from), Path::new(to), None).map_err(|e| e.to_string())
    }

    pub fn remove(&self, path: &str, is_dir: bool) -> Result<(), String> {
        self.remove_depth(path, is_dir, 0)
    }

    fn remove_depth(&self, path: &str, is_dir: bool, depth: usize) -> Result<(), String> {
        // A symbolic link is removed as a link. Its target is never entered: deleting a link that
        // points at / or at another user's folder must not delete what it points to.
        let is_link = self.sftp().lstat(Path::new(path)).map(|s| s.file_type().is_symlink()).unwrap_or(false);
        if !is_dir || is_link {
            return self.sftp().unlink(Path::new(path)).map_err(|e| e.to_string());
        }
        if depth >= MAX_DEPTH {
            return Err(format!("{path}: folders are nested too deeply"));
        }
        for e in self.list(path)? {
            let child = format!("{}/{}", path.trim_end_matches('/'), e.name);
            self.remove_depth(&child, e.is_dir && !e.is_link, depth + 1)?;
        }
        self.sftp().rmdir(Path::new(path)).map_err(|e| e.to_string())
    }

    pub fn read_file(&self, path: &str) -> Result<Vec<u8>, String> {
        self.read_file_limited(path, MAX_FILE_BYTES)
    }

    /// Read a remote file, refusing anything larger than `limit` (a server cannot exhaust memory).
    pub fn read_file_limited(&self, path: &str, limit: u64) -> Result<Vec<u8>, String> {
        let f = self.sftp().open(Path::new(path)).map_err(|e| e.to_string())?;
        let mut buf = Vec::new();
        f.take(limit + 1).read_to_end(&mut buf).map_err(|e| e.to_string())?;
        if buf.len() as u64 > limit {
            return Err(format!("{path} is larger than {} MB and was not opened", limit / (1024 * 1024)));
        }
        Ok(buf)
    }

    pub fn write_file(&self, path: &str, data: &[u8]) -> Result<(), String> {
        let mut f = self.sftp().create(Path::new(path)).map_err(|e| e.to_string())?;
        f.write_all(data).map_err(|e| e.to_string())?;
        Ok(())
    }

    pub fn upload(&self, local: &Path, remote: &str) -> Result<(), String> {
        let data = std::fs::read(local).map_err(|e| e.to_string())?;
        self.write_file(remote, &data)
    }

    pub fn download(&self, remote: &str, local: &Path) -> Result<(), String> {
        let data = self.read_file(remote)?;
        if let Some(p) = local.parent() {
            let _ = std::fs::create_dir_all(p);
        }
        std::fs::write(local, data).map_err(|e| e.to_string())
    }

    pub fn upload_folder(&self, local_dir: &Path, remote_dir: &str, progress: &mut dyn FnMut(&str)) -> Result<(), String> {
        self.upload_folder_depth(local_dir, remote_dir, progress, 0)
    }

    fn upload_folder_depth(&self, local_dir: &Path, remote_dir: &str, progress: &mut dyn FnMut(&str), depth: usize) -> Result<(), String> {
        if depth >= MAX_DEPTH {
            return Err(format!("{}: folders are nested too deeply", local_dir.display()));
        }
        let _ = self.mkdir(remote_dir); // may already exist
        for entry in std::fs::read_dir(local_dir).map_err(|e| e.to_string())? {
            let entry = entry.map_err(|e| e.to_string())?;
            let name = entry.file_name().to_string_lossy().to_string();
            let remote = format!("{}/{}", remote_dir.trim_end_matches('/'), name);
            // symbolic links are skipped: following them can loop forever or upload files from
            // outside the chosen folder
            let meta = std::fs::symlink_metadata(entry.path()).map_err(|e| e.to_string())?;
            if meta.file_type().is_symlink() {
                continue;
            }
            if meta.is_dir() {
                self.upload_folder_depth(&entry.path(), &remote, progress, depth + 1)?;
            } else {
                progress(&entry.path().to_string_lossy());
                self.upload(&entry.path(), &remote)?;
            }
        }
        Ok(())
    }

    pub fn download_folder(&self, remote_dir: &str, local_dir: &Path, progress: &mut dyn FnMut(&str)) -> Result<(), String> {
        self.download_folder_depth(remote_dir, local_dir, progress, 0)
    }

    fn download_folder_depth(&self, remote_dir: &str, local_dir: &Path, progress: &mut dyn FnMut(&str), depth: usize) -> Result<(), String> {
        if depth >= MAX_DEPTH {
            return Err(format!("{remote_dir}: folders are nested too deeply"));
        }
        std::fs::create_dir_all(local_dir).map_err(|e| e.to_string())?;
        for e in self.list(remote_dir)? {
            // a hostile server must not be able to write outside the chosen folder
            if !safe_name(&e.name) {
                return Err(format!("the server sent an unsafe file name: {:?}", e.name));
            }
            let remote = format!("{}/{}", remote_dir.trim_end_matches('/'), e.name);
            let local = local_dir.join(&e.name);
            if e.is_dir && e.is_link {
                continue; // linked folders are not followed (they can loop back on themselves)
            }
            if e.is_dir {
                self.download_folder_depth(&remote, &local, progress, depth + 1)?;
            } else {
                progress(&remote);
                self.download(&remote, &local)?;
            }
        }
        Ok(())
    }
}

pub type SharedSftp = Arc<parking_lot::Mutex<SftpClient>>;

pub fn join_remote(dir: &str, name: &str) -> String {
    let base = if dir.is_empty() { "/" } else { dir.trim_end_matches('/') };
    format!("{}/{}", if base.is_empty() { "" } else { base }, name)
}

pub fn parent_remote(path: &str) -> String {
    let t = path.trim_end_matches('/');
    match t.rfind('/') {
        Some(0) | None => "/".to_string(),
        Some(i) => t[..i].to_string(),
    }
}

#[cfg(test)]
mod tests {

    fn entry(name: &str, size: Option<u64>, mtime: Option<u64>) -> Entry {
        Entry { name: name.into(), size, mtime, ..Default::default() }
    }

    #[test]
    fn filemode_matches_python() {
        assert_eq!(filemode(0o100644), "-rw-r--r--");
        assert_eq!(filemode(0o040755), "drwxr-xr-x");
        assert_eq!(filemode(0o120777), "lrwxrwxrwx");
        assert_eq!(filemode(0o104755), "-rwsr-xr-x");
        assert_eq!(filemode(0o102644), "-rw-r-Sr--");
        assert_eq!(filemode(0o041777), "drwxrwxrwt");
        assert_eq!(filemode(0o041776), "drwxrwxrwT");
    }

    #[test]
    fn describe_formats_and_dashes() {
        let e = Entry { name: "a.txt".into(), size: Some(1234567), perm: Some(0o100600), ..Default::default() };
        let d = describe(&e);
        assert_eq!(d[0], "a.txt");
        assert_eq!(d[1], "-rw-------");
        assert_eq!(d[2], "1,234,567");
        assert_eq!(d[3], "\u{2014}");
        let none = describe(&entry("x", None, None));
        assert_eq!(none[1], "\u{2014}");
        assert_eq!(none[2], "\u{2014}");
        let dated = describe(&entry("x", Some(0), Some(1_700_000_000)));
        assert_eq!(dated[3].len(), "2023-11-14 22:13:20".len());
        assert_eq!(thousands(0), "0");
        assert_eq!(thousands(999), "999");
        assert_eq!(thousands(1000), "1,000");
    }

    #[test]
    fn filters_match_python_semantics() {
        let now = 1_000_000_000u64;
        let e = entry("Report.TXT", Some(1024), Some(now - 3600));
        assert!(matches(&e, "report", (None, None), None, now));
        assert!(!matches(&e, "zzz", (None, None), None, now));
        // [low, high)
        assert!(matches(&e, "", (Some(1024), Some(1 << 20)), None, now));
        assert!(!matches(&e, "", (None, Some(1024)), None, now));
        assert!(matches(&e, "", (None, None), Some(1), now));
        assert!(!matches(&entry("old", Some(1), Some(now - 2 * 86_400)), "", (None, None), Some(1), now));
        // in the future: not "in the last day"
        assert!(!matches(&entry("f", Some(1), Some(now + 10)), "", (None, None), Some(1), now));
        // a set filter fails entries missing that attribute
        assert!(!matches(&entry("m", None, None), "", (Some(0), None), None, now));
        assert!(!matches(&entry("m", None, None), "", (None, None), Some(30), now));
        assert!(matches(&entry("m", None, None), "", (None, None), None, now));
        assert_eq!(SIZE_FILTERS.map(|f| f.0), ["Any size", "Under 1 KiB", "1 KiB to <1 MiB", "1 MiB to <100 MiB", "100 MiB or more"]);
        assert_eq!(DATE_FILTERS.map(|f| f.0), ["Any date", "Last 24 hours", "Last 7 days", "Last 30 days"]);
    }

    #[test]
    fn sorting_puts_unknown_first_and_ignores_case() {
        let mut v = vec![entry("b", Some(5), Some(9)), entry("A", None, None), entry("c", Some(1), Some(3))];
        sort_entries(&mut v, SortColumn::Size, true);
        assert_eq!(v.iter().map(|e| e.name.as_str()).collect::<Vec<_>>(), ["A", "c", "b"]);
        sort_entries(&mut v, SortColumn::Name, true);
        assert_eq!(v.iter().map(|e| e.name.as_str()).collect::<Vec<_>>(), ["A", "b", "c"]);
        sort_entries(&mut v, SortColumn::Modified, false);
        assert_eq!(v.iter().map(|e| e.name.as_str()).collect::<Vec<_>>(), ["b", "c", "A"]);
    }
    use super::*;

    #[test]
    fn server_names_cannot_climb_out() {
        assert!(safe_name("notes.txt") && safe_name(".bashrc"));
        for bad in ["..", ".", "", "../x", "a/b", "a\\b", "x\0y"] {
            assert!(!safe_name(bad), "{bad:?}");
        }
    }

    #[test]
    fn path_helpers() {
        assert_eq!(join_remote("/home/a", "x"), "/home/a/x");
        assert_eq!(join_remote("/", "x"), "/x");
        assert_eq!(parent_remote("/home/a"), "/home");
        assert_eq!(parent_remote("/home"), "/");
        assert_eq!(parent_remote("/"), "/");
    }
}
