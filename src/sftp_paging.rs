//! Demand-driven SFTP browsing (port of core/sftp_paging.py).
//!
//! A folder is listed 20 entries at a time, and the next 20 are read from the server only when the
//! user asks for them. "Search location" walks the tree below a folder and "Disk usage" runs
//! `du -sh` for one item. Every job owns a private SSH channel, so it can be cancelled at once.

use crate::sftp::Entry;
use crossbeam_channel::{Receiver, Sender};
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

pub const PAGE: usize = 20;
/// Folders waiting to be searched; a search that needs more is refused.
pub const SEARCH_LIMIT: usize = 10_000;
/// Largest `du` answer accepted.
pub const USAGE_LIMIT: usize = 8192;

/// Take the next page from `source`: (rows, this was the last page).
pub fn next_page<T>(source: &mut impl Iterator<Item = T>) -> (Vec<T>, bool) {
    let batch: Vec<T> = source.by_ref().take(PAGE).collect();
    let done = batch.len() < PAGE;
    (batch, done)
}

/// `1536` -> `1.5 KiB`; below 1 KiB in bytes.
pub fn human_size(size: u64) -> String {
    if size < 1024 {
        return format!("{size} B");
    }
    let mut n = size as f64;
    for unit in ["KiB", "MiB", "GiB", "TiB", "PiB"] {
        n /= 1024.0;
        if n < 1024.0 || unit == "PiB" {
            return format!("{n:.1} {unit}");
        }
    }
    unreachable!()
}

/// `du -sh -- '<path>'`, quoted for a POSIX shell.
pub fn usage_command(path: &str) -> String {
    format!("du -sh -- {}", crate::mcp::quote_posix(path))
}

/// One listed or found item: its entry and full remote path.
#[derive(Clone, Debug)]
pub struct Row {
    pub entry: Entry,
    pub path: String,
}

/// Pages fetched so far for one folder. Only metadata is kept, never one widget per entry.
#[derive(Default, Debug)]
pub struct DirectoryPages {
    pub loaded: Vec<Vec<Row>>,
    pub index: usize,
    pub complete: bool,
}

impl DirectoryPages {
    pub fn received(&mut self, rows: Vec<Row>, done: bool) {
        if !rows.is_empty() {
            self.loaded.push(rows);
            self.index = self.loaded.len() - 1;
        }
        self.complete = done;
    }

    pub fn visit(&mut self, index: usize) -> bool {
        if index < self.loaded.len() {
            self.index = index;
            true
        } else {
            false
        }
    }

    pub fn rows(&self) -> &[Row] {
        self.loaded.get(self.index).map(Vec::as_slice).unwrap_or(&[])
    }

    pub fn label(&self) -> String {
        let page = if self.loaded.is_empty() { 0 } else { self.index + 1 };
        if self.complete { format!("Page {page} of {}", self.loaded.len()) } else { format!("Page {}", page.max(1)) }
    }
}

/// Where the walker reads folders from (SFTP in the app, a fake in tests).
pub trait Lister {
    /// Open a folder for reading; entries come one at a time from `next_entry`.
    fn open(&mut self, dir: &str) -> Result<(), ListError>;
    /// Next entry of the open folder (`None` at its end).
    fn next_entry(&mut self) -> Result<Option<Entry>, String>;
    /// Follow a symbolic link: is the target a folder?
    fn target_is_dir(&mut self, path: &str) -> bool;
}

#[derive(Debug)]
pub enum ListError {
    /// Missing or not permitted: a subfolder like this is skipped during a search.
    Skippable(String),
    Other(String),
}

impl ListError {
    fn text(self) -> String {
        match self {
            ListError::Skippable(e) | ListError::Other(e) => e,
        }
    }
}

/// Depth-first walk: a folder's children are opened only after the folder itself was read.
/// Without a query only `root` is listed and links to folders count as folders. With a query
/// the tree is searched (links are never followed) and only names containing it are returned.
pub struct Walk<L: Lister> {
    lister: L,
    root: String,
    todo: Vec<String>,
    open_dir: Option<String>,
    needle: Option<String>,
    stop: Arc<AtomicBool>,
    failed: bool,
}

impl<L: Lister> Walk<L> {
    pub fn new(lister: L, root: &str, query: Option<&str>, stop: Arc<AtomicBool>) -> Self {
        Self { lister, root: root.to_string(), todo: vec![root.to_string()], open_dir: None, needle: query.map(str::to_lowercase), stop, failed: false }
    }
}

fn join(dir: &str, name: &str) -> String {
    if dir.ends_with('/') { format!("{dir}{name}") } else { format!("{dir}/{name}") }
}

impl<L: Lister> Iterator for Walk<L> {
    type Item = Result<Row, String>;

    fn next(&mut self) -> Option<Self::Item> {
        loop {
            if self.stop.load(Ordering::SeqCst) || self.failed {
                return None;
            }
            let Some(dir) = self.open_dir.clone() else {
                let dir = self.todo.pop()?;
                match self.lister.open(&dir) {
                    Ok(()) => self.open_dir = Some(dir),
                    // an unreadable subfolder does not end the search; the starting folder does
                    Err(ListError::Skippable(_)) if dir != self.root => {}
                    Err(e) => {
                        self.failed = true;
                        return Some(Err(e.text()));
                    }
                }
                continue;
            };
            let e = match self.lister.next_entry() {
                Ok(Some(e)) => e,
                Ok(None) => {
                    self.open_dir = None;
                    continue;
                }
                Err(e) => {
                    self.failed = true;
                    return Some(Err(e));
                }
            };
            if e.name == "." || e.name == ".." || e.name.contains('/') {
                continue;
            }
            let path = join(&dir, &e.name);
            let mut entry = e;
            match &self.needle {
                Some(needle) => {
                    if entry.is_dir && !entry.is_link {
                        if self.todo.len() >= SEARCH_LIMIT {
                            self.failed = true;
                            return Some(Err("Search limit reached; choose a narrower location.".into()));
                        }
                        self.todo.push(path.clone());
                    }
                    if !entry.name.to_lowercase().contains(needle.as_str()) {
                        continue;
                    }
                }
                None => {
                    if entry.is_link {
                        entry.is_dir = self.lister.target_is_dir(&path);
                    }
                }
            }
            return Some(Ok(Row { entry, path }));
        }
    }
}

/// Reads folders over a private SFTP channel.
pub struct SftpLister {
    sftp: ssh2::Sftp,
    dir: Option<ssh2::File>,
}

impl SftpLister {
    pub fn new(sftp: ssh2::Sftp) -> Self {
        Self { sftp, dir: None }
    }
}

impl Lister for SftpLister {
    fn open(&mut self, dir: &str) -> Result<(), ListError> {
        self.dir = None;
        match self.sftp.opendir(Path::new(dir)) {
            Ok(f) => {
                self.dir = Some(f);
                Ok(())
            }
            // SFTP status 2 = no such file, 3 = permission denied
            Err(e) if matches!(e.code(), ssh2::ErrorCode::SFTP(2) | ssh2::ErrorCode::SFTP(3)) => Err(ListError::Skippable(format!("{dir}: {e}"))),
            Err(e) => Err(ListError::Other(format!("{dir}: {e}"))),
        }
    }

    fn next_entry(&mut self) -> Result<Option<Entry>, String> {
        let Some(f) = self.dir.as_mut() else { return Ok(None) };
        loop {
            match f.readdir() {
                Ok((p, st)) => {
                    let name = p.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_else(|| p.to_string_lossy().to_string());
                    return Ok(Some(Entry { name, is_dir: st.is_dir(), size: st.size, is_link: st.file_type().is_symlink(), perm: st.perm, mtime: st.mtime }));
                }
                // the ssh2 crate reports the end of a folder as LIBSSH2_ERROR_FILE ("no more files")
                Err(e) if e.code() == ssh2::ErrorCode::Session(ssh2::libssh2_sys::LIBSSH2_ERROR_FILE) => {
                    self.dir = None;
                    return Ok(None);
                }
                Err(e) if e.code() == ssh2::ErrorCode::Session(ssh2::libssh2_sys::LIBSSH2_ERROR_EAGAIN) => {}
                Err(e) => return Err(e.to_string()),
            }
        }
    }

    fn target_is_dir(&mut self, path: &str) -> bool {
        self.sftp.stat(Path::new(path)).map(|s| s.is_dir()).unwrap_or(false)
    }
}

/// A result from a job: rows, whether it finished, and a note (status text or `Error: ...`).
#[derive(Debug)]
pub struct Delivery {
    pub rows: Vec<Row>,
    pub done: bool,
    pub note: Option<String>,
}

/// A running listing, search or disk-usage job. Dropping or cancelling it stops the worker.
pub struct Task {
    stop: Arc<AtomicBool>,
    more: Sender<()>,
}

impl Task {
    /// Ask for the next page (listing) or the next 20 matches (search).
    pub fn more(&self) {
        let _ = self.more.send(());
    }

    pub fn cancel(&self) {
        self.stop.store(true, Ordering::SeqCst);
        let _ = self.more.send(());
    }
}

impl Drop for Task {
    fn drop(&mut self) {
        self.cancel();
    }
}

pub enum Job {
    List,
    Search(String),
    Usage,
}

/// Start a job on its own channel of `sess`. Results arrive through `deliver`.
pub fn start(sess: ssh2::Session, root: String, job: Job, deliver: impl Fn(Delivery) + Send + 'static) -> Task {
    let stop = Arc::new(AtomicBool::new(false));
    let (more_tx, more_rx) = crossbeam_channel::unbounded();
    // the first page is wanted right away
    let _ = more_tx.send(());
    let stop2 = stop.clone();
    std::thread::spawn(move || {
        let result = match job {
            Job::Usage => run_usage(&sess, &root, &stop2, &deliver),
            Job::List => sess.sftp().map_err(|e| e.to_string()).and_then(|sftp| run_pages(Walk::new(SftpLister::new(sftp), &root, None, stop2.clone()), None, &more_rx, &stop2, &deliver)),
            Job::Search(q) => sess.sftp().map_err(|e| e.to_string()).and_then(|sftp| run_pages(Walk::new(SftpLister::new(sftp), &root, Some(&q), stop2.clone()), Some(()), &more_rx, &stop2, &deliver)),
        };
        if let Err(e) = result {
            if !stop2.load(Ordering::SeqCst) {
                deliver(Delivery { rows: vec![], done: true, note: Some(format!("Error: {e}")) });
            }
        }
        crate::session::request_repaint();
    });
    Task { stop, more: more_tx }
}

/// Hand out pages on request. A search shows each match as soon as it is found.
pub fn run_pages(mut source: impl Iterator<Item = Result<Row, String>>, search: Option<()>, more: &Receiver<()>, stop: &AtomicBool, deliver: &dyn Fn(Delivery)) -> Result<(), String> {
    while more.recv().is_ok() {
        if stop.load(Ordering::SeqCst) {
            return Ok(());
        }
        if search.is_some() {
            let mut count = 0;
            for row in source.by_ref().take(PAGE) {
                if stop.load(Ordering::SeqCst) {
                    return Ok(());
                }
                count += 1;
                deliver(Delivery { rows: vec![row?], done: false, note: (count < PAGE).then(|| "Searching…".to_string()) });
                crate::session::request_repaint();
            }
            if stop.load(Ordering::SeqCst) {
                return Ok(());
            }
            if count < PAGE {
                deliver(Delivery { rows: vec![], done: true, note: None });
                return Ok(());
            }
        } else {
            let (rows, done) = next_page(&mut source);
            let rows = rows.into_iter().collect::<Result<Vec<_>, _>>()?;
            if stop.load(Ordering::SeqCst) {
                return Ok(());
            }
            deliver(Delivery { rows, done, note: None });
            crate::session::request_repaint();
            if done {
                return Ok(());
            }
        }
    }
    Ok(())
}

fn run_usage(sess: &ssh2::Session, path: &str, stop: &AtomicBool, deliver: &dyn Fn(Delivery)) -> Result<(), String> {
    use std::io::Read;
    let mut ch = sess.channel_session().map_err(|e| e.to_string())?;
    ch.handle_extended_data(ssh2::ExtendedData::Merge).map_err(|e| e.to_string())?;
    ch.exec(&usage_command(path)).map_err(|e| e.to_string())?;
    let mut raw = Vec::new();
    ch.by_ref().take(USAGE_LIMIT as u64 + 1).read_to_end(&mut raw).map_err(|e| e.to_string())?;
    if raw.len() > USAGE_LIMIT {
        return Err("Disk usage output exceeded limit".into());
    }
    let text = String::from_utf8_lossy(&raw).trim().to_string();
    let _ = ch.wait_close();
    if ch.exit_status().unwrap_or(1) != 0 {
        return Err(if text.is_empty() { "du is unavailable on this host".into() } else { text });
    }
    if !stop.load(Ordering::SeqCst) {
        deliver(Delivery { rows: vec![], done: true, note: Some(text) });
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;

    struct Fake {
        tree: HashMap<String, Vec<Entry>>,
        open: Vec<Entry>,
        stats: std::rc::Rc<std::cell::Cell<usize>>,
        reads: std::rc::Rc<std::cell::Cell<usize>>,
    }

    fn file(name: &str) -> Entry {
        Entry { name: name.into(), size: Some(1), ..Default::default() }
    }
    fn dir(name: &str) -> Entry {
        Entry { name: name.into(), is_dir: true, ..Default::default() }
    }
    fn link(name: &str) -> Entry {
        Entry { name: name.into(), is_link: true, ..Default::default() }
    }

    impl Lister for Fake {
        fn open(&mut self, d: &str) -> Result<(), ListError> {
            let mut v = self.tree.get(d).cloned().ok_or_else(|| ListError::Skippable(format!("{d}: no such file")))?;
            v.reverse();
            self.open = v;
            Ok(())
        }
        fn next_entry(&mut self) -> Result<Option<Entry>, String> {
            let e = self.open.pop();
            if e.is_some() {
                self.reads.set(self.reads.get() + 1);
            }
            Ok(e)
        }
        fn target_is_dir(&mut self, _p: &str) -> bool {
            self.stats.set(self.stats.get() + 1);
            true
        }
    }

    fn fake(tree: &[(&str, Vec<Entry>)]) -> Fake {
        Fake { tree: tree.iter().map(|(k, v)| (k.to_string(), v.clone())).collect(), open: vec![], stats: Default::default(), reads: Default::default() }
    }

    fn walk(f: Fake, root: &str, q: Option<&str>) -> Walk<Fake> {
        Walk::new(f, root, q, Arc::new(AtomicBool::new(false)))
    }

    #[test]
    fn only_twenty_consumed() {
        let mut source = 0..56;
        assert_eq!(next_page(&mut source), ((0..20).collect(), false));
        assert_eq!(source.next(), Some(20));
    }

    #[test]
    fn page_boundaries() {
        for n in [0, 1, 19, 20, 21, 40, 43] {
            let mut source = 0..n;
            let mut all = vec![];
            loop {
                let (b, done) = next_page(&mut source);
                all.extend(b);
                if done {
                    break;
                }
            }
            assert_eq!(all, (0..n).collect::<Vec<_>>());
        }
    }

    fn rows(n: std::ops::Range<usize>) -> Vec<Row> {
        n.map(|i| Row { entry: file(&i.to_string()), path: format!("/{i}") }).collect()
    }

    #[test]
    fn partial_final_page_and_back() {
        let mut p = DirectoryPages::default();
        let mut src = rows(0..43).into_iter();
        let (b, d) = next_page(&mut src);
        p.received(b, d);
        assert_eq!(p.label(), "Page 1");
        let (b, d) = next_page(&mut src);
        p.received(b, d);
        assert_eq!(p.rows()[0].path, "/20");
        assert!(p.visit(0));
        assert_eq!(p.rows()[0].path, "/0");
        assert!(p.visit(1));
        let (b, d) = next_page(&mut src);
        p.received(b, d);
        assert_eq!(p.label(), "Page 3 of 3");
        assert_eq!(p.rows().len(), 3);
        assert!(!p.visit(3));
    }

    #[test]
    fn exact_multiple_has_no_blank_final_page_and_empty_folder() {
        let mut p = DirectoryPages::default();
        let mut src = rows(0..40).into_iter();
        loop {
            let (b, d) = next_page(&mut src);
            p.received(b, d);
            if d {
                break;
            }
        }
        assert_eq!(p.label(), "Page 2 of 2");
        assert_eq!(p.rows().len(), 20);
        let mut e = DirectoryPages::default();
        e.received(vec![], true);
        assert!(!e.visit(0));
        assert!(e.rows().is_empty());
    }

    #[test]
    fn search_does_not_follow_links_and_ignores_case() {
        let f = fake(&[("/", vec![dir("sub"), link("link")]), ("/sub", vec![file("f.LOG"), file("other")])]);
        let stats = f.stats.clone();
        let found: Vec<String> = walk(f, "/", Some("log")).map(|r| r.unwrap().path).collect();
        assert_eq!(found, ["/sub/f.LOG"]);
        assert_eq!(stats.get(), 0, "links are not followed while searching");
    }

    #[test]
    fn listing_resolves_links_and_stays_in_the_folder() {
        let f = fake(&[("/srv", vec![dir("a"), link("l"), file(".."), file("x")]), ("/srv/a", vec![file("deep")])]);
        let got: Vec<(String, bool)> = walk(f, "/srv", None).map(|r| r.map(|r| (r.path, r.entry.is_dir)).unwrap()).collect();
        assert_eq!(got, [("/srv/a".to_string(), true), ("/srv/l".to_string(), true), ("/srv/x".to_string(), false)]);
    }

    #[test]
    fn unreadable_subfolders_are_skipped_but_the_root_is_not() {
        let f = fake(&[("/", vec![dir("gone"), file("a")])]);
        let found: Vec<String> = walk(f, "/", Some("a")).map(|r| r.unwrap().path).collect();
        assert_eq!(found, ["/a"]);
        let mut w = walk(fake(&[]), "/missing", None);
        assert!(w.next().unwrap().is_err());
        assert!(w.next().is_none());
    }

    #[test]
    fn stop_ends_a_search() {
        let stop = Arc::new(AtomicBool::new(false));
        let mut w = Walk::new(fake(&[("/", vec![file("a1"), file("a2")])]), "/", Some("a"), stop.clone());
        assert_eq!(w.next().unwrap().unwrap().path, "/a1");
        stop.store(true, Ordering::SeqCst);
        assert!(w.next().is_none());
    }

    #[test]
    fn listing_reads_only_what_is_asked_for() {
        let many: Vec<Entry> = (0..1000).map(|i| file(&i.to_string())).collect();
        let f = fake(&[("/", many)]);
        let reads = f.reads.clone();
        let stop = Arc::new(AtomicBool::new(false));
        let source = Walk::new(f, "/", None, stop.clone());
        let (more_tx, more_rx) = crossbeam_channel::unbounded();
        let got = std::cell::RefCell::new(vec![]);
        more_tx.send(()).unwrap();
        more_tx.send(()).unwrap();
        drop(more_tx);
        run_pages(source, None, &more_rx, &stop, &|d: Delivery| got.borrow_mut().push(d.rows.len())).unwrap();
        assert_eq!(*got.borrow(), [20, 20]);
        assert_eq!(reads.get(), 40, "nothing beyond the requested pages is read");
    }

    #[test]
    fn search_shows_matches_as_found_then_pauses() {
        let many: Vec<Entry> = (0..30).map(|i| file(&format!("m{i}"))).collect();
        let stop = Arc::new(AtomicBool::new(false));
        let source = Walk::new(fake(&[("/", many)]), "/", Some("m"), stop.clone());
        let (more_tx, more_rx) = crossbeam_channel::unbounded();
        let got = std::cell::RefCell::new(vec![]);
        more_tx.send(()).unwrap();
        drop(more_tx);
        run_pages(source, Some(()), &more_rx, &stop, &|d: Delivery| got.borrow_mut().push((d.rows.len(), d.done, d.note))).unwrap();
        let got = got.into_inner();
        assert_eq!(got.len(), 20, "one delivery per match, then wait for 'Next 20 matches'");
        assert_eq!(got[0], (1, false, Some("Searching…".into())));
        assert_eq!(got[19], (1, false, None));
    }

    #[test]
    fn sizes_and_quoting() {
        assert_eq!(human_size(0), "0 B");
        assert_eq!(human_size(1023), "1023 B");
        assert_eq!(human_size(1536), "1.5 KiB");
        assert_eq!(human_size(1024 * 1024 * 1024), "1.0 GiB");
        assert_eq!(usage_command("/var/log"), "du -sh -- /var/log");
        assert_eq!(usage_command("/tmp/a ' b; dollar$"), "du -sh -- '/tmp/a '\"'\"' b; dollar$'");
    }
}
