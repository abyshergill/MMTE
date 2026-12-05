from __future__ import annotations
import queue
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
from core.scrolling import history_window
from core.screen_pair import ScreenPair, qt_column
import pyte
from PyQt6.QtGui import QTextCharFormat, QColor, QFont, QTextCursor
from core.theme import TERMINAL_BG, TERMINAL_FG, TERMINAL_ACCENT, PALETTE, terminal_colors
from core.log_clean import LogCleaner
from core.terminal_highlight import FORMATS as HIGHLIGHT_FORMATS, highlight_spans

if TYPE_CHECKING:
    from gui.main_window import TerminalApp
    from core.connections import BaseConnection
    from gui.terminal_widget import TerminalWidget

DEFAULT_COLS = 80
DEFAULT_ROWS = 24


class ScriptStopped(Exception):
    """Raised inside automation code (TTL / Python scripts) when the user
    requests the running script be stopped."""


def _running_event() -> threading.Event:
    # Set == "not paused" (i.e. free to run). Cleared == paused.
    e = threading.Event()
    e.set()
    return e


@dataclass(eq=False)
class TerminalSession:
    app: "TerminalApp"
    name: str
    frame: object          # the QWidget wrapper placed in the QStackedWidget
    terminal: object       # the TerminalWidget (QPlainTextEdit subclass)
    incoming: queue.Queue[str] = field(default_factory=queue.Queue)
    connection: "BaseConnection" | None = None
    connected_label: str = "Disconnected"
    # True from the moment a connect attempt starts until it succeeded or failed;
    # lets scripts wait for the attempt instead of racing the worker thread.
    connecting: bool = False
    log_enabled: bool = False
    log_paused: bool = False
    log_file: object | None = None
    log_cleaner: LogCleaner = field(default_factory=LogCleaner)
    recv_buffer: str = ""
    recv_condition: threading.Condition = field(default_factory=threading.Condition)
    cols: int = DEFAULT_COLS
    rows: int = DEFAULT_ROWS
    awaiting_prompt: bool = False
    prompt_row: int = -1
    prompt_col: int = 0
    scroll_offset: int = 0
    connection_lost_notified: bool = False
    sftp_hops: list = field(default_factory=list)
    active_hop_index: int = 0
    script_running: bool = False
    script_name: str = ""
    script_stop_event: threading.Event = field(default_factory=threading.Event)
    script_pause_event: threading.Event = field(default_factory=_running_event)
    # Colourise plain (default-colour) output with core.terminal_highlight.
    highlight: bool = True
    # Active core.macro_recorder.MacroRecorder while "Record Macro" is on for this terminal.
    recorder: object | None = None
    # What the user typed since the last Enter. ``typed_line_dirty`` is set once history,
    # tab completion or cursor keys were used; the command is then read back from the screen.
    typed_line: str = ""
    typed_line_dirty: bool = False

    def __post_init__(self):
        self.screen = ScreenPair(self.cols, self.rows, lambda data: self.send(data) if self.connection else None)
        self.stream = pyte.Stream(self.screen)
        self._formats_ready = False
        self._format_cache: dict[str | None, QTextCharFormat] = {}
        self._resize_job = None
        # Size last announced to the remote side (None: not announced on this connection yet).
        self.remote_size: tuple[int, int] | None = None

    @property
    def alt_screen_active(self) -> bool:
        return self.screen.alternate

    def sync_remote_size(self) -> None:
        """Tell the remote side the size that is shown, unless it already knows it."""
        if not self.connection:
            self.remote_size = None
            return
        size = (self.cols, self.rows)
        if self.remote_size == size:
            return
        try:
            self.connection.resize(*size)
            self.remote_size = size
        except Exception:
            pass

    def resize(self, cols: int, rows: int) -> None:
        cols = max(cols, 20)
        rows = max(rows, 5)
        changed = (cols, rows) != (self.cols, self.rows)
        if changed:
            self.cols, self.rows = cols, rows
            try:
                self.screen.resize(rows, cols)
            except Exception:
                pass
        # Even when the local size did not change, the remote side may not know it yet (a new
        # connection): otherwise the shell wraps at the wrong column and vi/nano draw off-screen.
        self.sync_remote_size()
        if changed:
            self.render()

    def scroll_history(self, delta_lines: int, *, defer_render=False) -> bool:
        try:
            max_offset = len(self.screen.history.top)
        except Exception:
            max_offset = 0
        target = max(0, min(self.scroll_offset + delta_lines, max_offset))
        if target == self.scroll_offset:
            return False
        self.scroll_offset = target
        if not defer_render:
            self.render()
        return True

    def snap_to_live(self) -> None:
        if self.scroll_offset:
            self.scroll_offset = 0
            self.render()

    def _widget_alive(self) -> bool:
        try:
            # Accessing a property on a deleted PyQt wrapper raises RuntimeError.
            self.terminal.isVisible()
            return True
        except RuntimeError:
            return False
        except Exception:
            return True

    def append(self, data: str) -> None:
        if not self._widget_alive():
            return
        try:
            self.stream.feed(data)
        except Exception:
            pass
        plugins = getattr(self.app, "plugins", None)
        if plugins is not None and getattr(plugins, "output_hooks", None):
            plugins.dispatch_output(self, data)
        with self.recv_condition:
            self.recv_buffer += data
            if len(self.recv_buffer) > 250_000:
                self.recv_buffer = self.recv_buffer[-125_000:]
            self.recv_condition.notify_all()
        if self.log_enabled and not self.log_paused and self.log_file:
            try:
                text = self.log_cleaner.feed(data)
                if text:
                    self.log_file.write(text)
                    self.log_file.flush()
            except Exception:
                pass

    def _setup_formats(self) -> None:
        settings = getattr(self.app, "settings", {})
        fg, bg = terminal_colors(settings)
        light_paper = QColor(bg).lightness() > 160
        default = QTextCharFormat()
        default.setForeground(QColor(fg))
        self._format_cache[None] = default

        reverse = QTextCharFormat()
        reverse.setForeground(QColor(bg))
        reverse.setBackground(QColor(fg))
        self._format_cache["reverse"] = reverse

        bold = QTextCharFormat()
        bold.setForeground(QColor(fg))
        bold.setFontWeight(QFont.Weight.Bold)
        self._format_cache["bold"] = bold

        for name, color in PALETTE.items():
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(color).darker(190) if light_paper else QColor(color))
            self._format_cache[f"fg_{name}"] = fmt

        for name, (color, is_bold, underline) in HIGHLIGHT_FORMATS.items():
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(color).darker(190) if light_paper else QColor(color))
            if is_bold:
                fmt.setFontWeight(QFont.Weight.Bold)
            if underline:
                fmt.setFontUnderline(True)
            self._format_cache[f"hl_{name}"] = fmt

    def _tag_for_char(self, char) -> str | None:
        if getattr(char, "reverse", False):
            return "reverse"
        fg = getattr(char, "fg", "default")
        if fg and fg != "default":
            candidate = f"fg_{fg}"
            if candidate in self._format_cache:
                return candidate
        if getattr(char, "bold", False):
            return "bold"
        return None

    def render(self) -> None:
        if not self._widget_alive():
            return
        text_widget: "TerminalWidget" = self.terminal
        if not self._formats_ready:
            self._setup_formats()
            self._formats_ready = True

        screen = self.screen
        rows = screen.lines
        cols = screen.columns
        history_size = len(screen.history.top)
        self.scroll_offset = min(self.scroll_offset, history_size)
        text_widget.sync_history_bar(history_size, self.scroll_offset, rows)
        if self.scroll_offset > 0:
            from_history = history_window(screen.history.top, self.scroll_offset, rows)
            remaining = rows - len(from_history)
            from_buffer = [screen.buffer[y] for y in range(remaining)] if remaining > 0 else []
            display_rows = from_history + from_buffer
        else:
            display_rows = [screen.buffer[y] for y in range(rows)]

        text_widget.setUpdatesEnabled(False)
        try:
            cursor = QTextCursor(text_widget.document())
            cursor.beginEditBlock()
            cursor.select(QTextCursor.SelectionType.Document)
            cursor.removeSelectedText()
            cursor.movePosition(QTextCursor.MoveOperation.Start)
            default_fmt = self._format_cache[None]

            highlight = self.highlight and not self.alt_screen_active
            for row_idx, row in enumerate(display_rows):
                run_text = ""
                run_tag: str | None = None
                first_run = True
                overlay: list[str | None] | None = None
                if highlight:
                    line = "".join(row[x].data or " " for x in range(cols))
                    spans = highlight_spans(line)
                    if spans:
                        overlay = [None] * cols
                        for start, end, hl_tag in spans:
                            name = f"hl_{hl_tag}"
                            for x in range(start, min(end, cols)):
                                overlay[x] = name
                for x in range(cols):
                    char = row[x]
                    if char.data == "":
                        # right half of a wide (CJK / emoji) character: the glyph already covers it;
                        # drawing a space here would push the rest of the row one column right
                        continue
                    tag = self._tag_for_char(char)
                    if overlay is not None and overlay[x] is not None and (tag is None or tag == "bold"):
                        tag = overlay[x]
                    ch = char.data or " "
                    if tag != run_tag:
                        if run_text or not first_run:
                            cursor.insertText(run_text, self._format_cache.get(run_tag, default_fmt))
                        run_text = ch
                        run_tag = tag
                        first_run = False
                    else:
                        run_text += ch
                if run_text or first_run:
                    cursor.insertText(run_text, self._format_cache.get(run_tag, default_fmt))
                if row_idx < len(display_rows) - 1:
                    cursor.insertText("\n", default_fmt)

            cursor.endEditBlock()
            if self.scroll_offset == 0:
                doc = text_widget.document()
                block_num = min(screen.cursor.y, max(doc.blockCount() - 1, 0))
                block = doc.findBlockByNumber(block_num)
                col = min(screen.cursor.x, max(cols - 1, 0))
                pos = block.position() + min(qt_column(screen.buffer[block_num], col), max(block.length() - 1, 0))
                cur2 = text_widget.textCursor()
                cur2.setPosition(pos)
                text_widget.setTextCursor(cur2)
                text_widget.set_terminal_cursor(block_num, pos - block.position(),
                                                not screen.cursor.hidden)
            else:
                text_widget.set_terminal_cursor(0, 0, False)
        finally:
            text_widget.setUpdatesEnabled(True)

    def send(self, data: str) -> None:
        if not self.connection:
            if not self.connection_lost_notified:
                self.incoming.put("\r\n[No active connection]\r\n")
                self.connection_lost_notified = True
            return
        try:
            # What is typed is echoed back by the remote side and logged from there.
            self.connection.send(data)
        except Exception as exc:
            self.incoming.put(f"\r\n[Send error: {exc}]\r\n")
            try:
                self.connection.close()
            except Exception:
                pass
            self.connection = None
            self.connected_label = "Disconnected"
            self.connection_lost_notified = True

    def wait_for(self, pattern: str, timeout: float = 60.0, case_sensitive: bool = True) -> bool:
        """Block until ``pattern`` appears in the received data or on the rendered screen.

        ``script_checkpoint`` can block for as long as the user keeps the script paused,
        so it must never run while holding ``recv_condition`` (that would freeze the
        GUI thread inside ``append``).
        """
        deadline = time.time() + timeout
        needle = pattern if case_sensitive else pattern.lower()
        while True:
            self.script_checkpoint()  # outside the lock: may block while paused
            with self.recv_condition:
                haystack = self.recv_buffer if case_sensitive else self.recv_buffer.lower()
                if needle in haystack:
                    return True
                try:
                    # ``display`` yields one fully padded string per screen row; iterating
                    # ``screen.buffer`` rows yields column indexes, not characters.
                    for line_str in self.screen.display:
                        if not case_sensitive:
                            line_str = line_str.lower()
                        if needle in line_str:
                            return True
                except Exception:
                    pass
                remaining = deadline - time.time()
                if remaining <= 0:
                    return False
                self.recv_condition.wait(min(0.2, remaining))

    def clear_wait_buffer(self) -> None:
        with self.recv_condition:
            self.recv_buffer = ""

    def recent_output(self, max_chars: int = 6000) -> str:
        """Return sanitized recent terminal scrollback, including history rows."""
        if max_chars <= 0:
            return ""
        try:
            rows = list(self.screen.history.top)
            rows.extend(self.screen.buffer[y] for y in range(self.rows))
            text = "\n".join(
                "".join(row[x].data or " " for x in range(self.cols)).rstrip()
                for row in rows
            ).rstrip()
            return text[-max_chars:]
        except Exception:
            try:
                return self.terminal.toPlainText()[-max_chars:]
            except Exception:
                return ""

    def clear_screen(self) -> None:
        """Fully clear the terminal. Clearing only the QTextEdit widget is not
        enough: render() always repaints from self.screen's buffer, so the
        next render() call (e.g. triggered by the next byte of incoming data)
        would silently restore the 'cleared' content. Reset the underlying
        pyte screen buffer/history too so the clear actually sticks."""
        try:
            self.screen.reset()
        except Exception:
            pass
        self.scroll_offset = 0
        with self.recv_condition:
            self.recv_buffer = ""
        self.render()

    def script_checkpoint(self) -> None:
        """Call periodically from automation loops (TTL macro steps, python
        script send/wait calls). Blocks while the script is paused, and
        raises ScriptStopped if the user requested Stop."""
        if self.script_stop_event.is_set():
            raise ScriptStopped()
        self.script_pause_event.wait()
        if self.script_stop_event.is_set():
            raise ScriptStopped()

    def start_script(self, name: str) -> None:
        self.script_running = True
        self.script_name = name
        self.script_stop_event.clear()
        self.script_pause_event.set()

    def finish_script(self) -> None:
        self.script_running = False
        self.script_name = ""
        self.script_stop_event.clear()
        self.script_pause_event.set()

    def request_stop_script(self) -> None:
        self.script_stop_event.set()
        self.script_pause_event.set()  # unblock if currently paused

    def toggle_pause_script(self) -> bool:
        """Returns True if now paused, False if now resumed."""
        if self.script_pause_event.is_set():
            self.script_pause_event.clear()
            return True
        else:
            self.script_pause_event.set()
            return False

    def enable_custom_logging(self, file_path: Path) -> None:
        if self.log_enabled:
            return
        file_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_file = file_path.open("a", encoding="utf-8", errors="replace")
        self.log_cleaner = LogCleaner()
        self.log_enabled = True
        self.log_paused = False

    def pause_logging(self) -> None:
        if self.log_enabled and not self.log_paused:
            self.log_paused = True

    def resume_logging(self) -> None:
        if self.log_enabled and self.log_paused:
            self.log_paused = False

    def disable_logging(self, file_path: "Path | str | None" = None) -> None:
        if file_path is not None and self.log_file is not None:
            try:
                current_path = Path(self.log_file.name).resolve()
                target_path = Path(file_path).resolve()
                if current_path != target_path:
                    # A different log than the one currently open; nothing to do.
                    return
            except Exception:
                pass
        was_enabled = self.log_enabled
        self.log_enabled = False
        self.log_paused = False
        try:
            if self.log_file:
                try:
                    tail = self.log_cleaner.flush()
                    if tail:
                        self.log_file.write(tail)
                except Exception:
                    pass
                self.log_file.close()
        finally:
            self.log_file = None

    def close(self) -> None:
        self.close_sftp_hops()
        try:
            if self.connection:
                self.connection.close()
        finally:
            self.connection = None
            self.connected_label = "Disconnected"
            self.connection_lost_notified = False
            self.disable_logging()

    def close_sftp_hops(self) -> None:
        while self.sftp_hops:
            hop = self.sftp_hops.pop()
            try:
                if hop.get("sftp"):
                    hop["sftp"].close()
            except Exception:
                pass
            try:
                if hop.get("client"):
                    hop["client"].close()
            except Exception:
                pass
        self.active_hop_index = 0


@dataclass(eq=False)
class PlaylistItem:
    path: str
    timeout: float
    target_session: TerminalSession
    status: str = "Pending"
