"""Demand-driven SFTP browsing. Each task owns a private SSH channel."""
import errno
from itertools import islice
import posixpath
import shlex
import stat
import threading

PAGE = 20


def pages(source):
    while True:
        batch = list(islice(source, PAGE))
        yield batch, len(batch) < PAGE
        if len(batch) < PAGE: return


def entries(sftp, root, stop, query=None):
    # Iterative depth-first traversal; only open a child after finishing its parent.
    todo = [root]; needle = query.casefold() if query else None
    while todo and not stop.is_set():
        directory = todo.pop()
        try:
            for e in sftp.listdir_iter(directory, read_aheads=1):
                if stop.is_set(): return
                if e.filename in ('.','..') or '/' in e.filename: continue
                path = posixpath.join(directory,e.filename)
                folder = stat.S_ISDIR(e.st_mode or 0)
                if needle:
                    if folder:
                        if len(todo) >= 10000: raise ValueError('Search limit reached; choose a narrower location.')
                        todo.append(path)
                elif stat.S_ISLNK(e.st_mode or 0):
                    try: folder = stat.S_ISDIR(sftp.stat(path).st_mode or 0)
                    except OSError: pass
                if not needle or needle in e.filename.casefold(): yield e, folder, path
        except OSError as exc:
            if directory == root or exc.errno not in (errno.ENOENT, errno.EACCES): raise


def usage_command(path):
    return 'du -sh -- ' + shlex.quote(path)


class Task:
    def __init__(self):
        self.stop = threading.Event(); self.more = threading.Event(); self.channel = None
        self.more.set()

    def cancel(self):
        self.stop.set(); self.more.set()
        if self.channel is not None:
            threading.Thread(target=self.channel.close, daemon=True).start()

    def run(self, transport, root, query, usage, deliver):
        channel = None
        try:
            channel = self.channel = transport.open_session(timeout=12)
            if self.stop.is_set(): return
            channel.settimeout(30)
            if usage:
                channel.set_combine_stderr(True); channel.exec_command(usage_command(root))
                with channel.makefile('rb') as stream: raw = stream.read(8193)
                if len(raw)>8192: raise ValueError('Disk usage output exceeded limit')
                text = raw.decode(errors='replace').strip()
                if channel.recv_exit_status() != 0: raise ValueError(text or 'du is unavailable on this host')
                if not self.stop.is_set(): deliver([], True, text)
            else:
                import paramiko
                channel.invoke_subsystem('sftp'); sftp = paramiko.SFTPClient(channel)
                source = entries(sftp, root, self.stop, query)
                batches = pages(source)
                while self.more.wait() and not self.stop.is_set():
                    self.more.clear()
                    if query:
                        # Show sparse matches immediately, not only after collecting 20.
                        count = 0
                        for row in islice(source, PAGE):
                            if self.stop.is_set(): return
                            count += 1
                            deliver([row], False, 'Searching…' if count < PAGE else None)
                        if self.stop.is_set(): return
                        if count < PAGE:
                            deliver([], True, None); break
                    else:
                        rows, done = next(batches)
                        if self.stop.is_set(): return
                        deliver(rows, done, None)
                        if done: break
        except Exception as exc:
            if not self.stop.is_set(): deliver([], True, 'Error: ' + str(exc))
        finally:
            if channel is not None: channel.close()


def human_size(size):
    n = size
    for unit in ('B','KiB','MiB','GiB','TiB','PiB'):
        if n < 1024 or unit == 'PiB': return f'{n} B' if unit == 'B' else f'{n:.1f} {unit}'
        n /= 1024


class DirectoryPages:
    """One directory cursor; retain fetched metadata, not one widget per entry."""
    def __init__(self):
        self.loaded = []
        self.index = 0
        self.complete = False

    def received(self, rows, done):
        if rows:
            self.loaded.append(rows)
            self.index = len(self.loaded) - 1
        self.complete = done

    def visit(self, index):
        if not 0 <= index < len(self.loaded):
            return False
        self.index = index
        return True

    @property
    def rows(self):
        return self.loaded[self.index] if self.loaded else []

    @property
    def label(self):
        page = self.index + 1 if self.loaded else 0
        return f'Page {page} of {len(self.loaded)}' if self.complete else f'Page {page or 1}'
