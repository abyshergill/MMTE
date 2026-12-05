from __future__ import annotations

import datetime as dt
import os
import posixpath
import queue
import re
import sys
import tempfile
import threading
import uuid
from time import monotonic as time_monotonic
from pathlib import Path

from PyQt6.QtCore import QSize, Qt, QTimer, QUrl
from PyQt6.QtGui import QActionGroup, QDesktopServices, QColor, QFont, QFontDatabase, QFontMetricsF, QIcon
from PyQt6.QtWidgets import (
    QInputDialog,
    QApplication,
    QColorDialog,
    QDialog,
    QDockWidget,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QTabBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from gui.mcp_sharing import Sharing
from core.app_settings import AppSettings
from core.config import APP_NAME, CONFIG_DIR, LOG_DIR, PROFILES_FILE, TELNET_PROFILES_FILE
from core.connections import BaseConnection, RawConnection, SSHConnection, SerialConnection, TelnetConnection
from core.models import ScriptStopped, TerminalSession
from core.profile_store import ProfileStore
from core.script_engine import TeraTermMacroRunner, execute_python_script_sync
from core.plugins import PluginManager, USER_PLUGIN_DIR
from core.macro_recorder import MacroRecorder, extract_command, extract_prompt, is_secret_prompt, parse_editor_command
from core.sftp_hops import get_active_sftp, get_hops
from core.theme import terminal_colors
from gui import icons
from gui.close_button import CloseButton
from gui.daw_manager import MultiScriptDialog
from gui.dialogs import RenameDialog, SamplesDialog, SerialDialog, SSHDialog, TelnetDialog
from gui.helpers import _AfterBridge, set_hand_cursor
from gui.profiles_dialog import ProfilesDialog
from gui.rag_dialog import RAGManagementDialog
from gui.macro_dialog import MacroRecordDialog
from gui.session_label import InlineRenameEdit, _SessionLabel
from gui.sftp_dialog import SFTPBrowserDialog
from gui.bracket_keys import bracket_control
from gui.terminal_widget import TerminalWidget
from core.qt_theme import apply_selected_theme

from gui.ai_assistant_panel import AIAssistantPanel


class TerminalApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1340, 780)
        self.setMinimumSize(1020, 620)

        icon_path = Path(__file__).resolve().parent.parent / "assets" / "icon.svg"
        if icon_path.exists():
            try:
                self.setWindowIcon(QIcon(str(icon_path)))
            except Exception:
                pass

        self._after_bridge = _AfterBridge()
        self.settings = AppSettings()
        self._text_editor = None
        self._rec_blink_on = True

        self.profile_store = ProfileStore(PROFILES_FILE)
        self.telnet_profile_store = ProfileStore(TELNET_PROFILES_FILE)
        self.sessions: list[TerminalSession] = []
        self.active_session: TerminalSession | None = None
        self.session_list_rows: dict[TerminalSession, QListWidgetItem] = {}

        self.plugins = PluginManager(self)
        self.plugins.load_all()

        self._build_ui()
        self.new_terminal()

        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self.poll_queues)
        self._poll_timer.start(40)

        self._rec_timer = QTimer(self)
        self._rec_timer.timeout.connect(self._blink_recording)
        self._rec_timer.start(600)

    def after(self, ms, callback, *args, **kwargs):
        if threading.current_thread() is threading.main_thread():
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda: callback(*args, **kwargs))
            timer.start(max(int(ms), 0))
            return timer
        else:
            self._after_bridge.request.emit(callback, args, kwargs)
            return None

    def after_cancel(self, job):
        if job is not None:
            try:
                job.stop()
            except Exception:
                pass

    def toggle_sidebar(self):
        self.sidebar.setVisible(not self.sidebar.isVisible())
        self._sidebar_btn.setText("\u276f" if not self.sidebar.isVisible() else "\u276e")
        self.sidebar_show_btn.setVisible(not self.sidebar.isVisible())

    # --- plugins --------------------------------------------------------------------
    def _build_plugins_menu(self) -> None:
        menu = self._plugins_menu
        menu.clear()
        any_actions = False
        for info in self.plugins.plugins:
            if info.loaded and info.menu_actions:
                sub = menu.addMenu(info.name)
                for text, callback, shortcut in info.menu_actions:
                    action = sub.addAction(text, lambda cb=callback: self._run_plugin_callback(cb))
                    if shortcut:
                        action.setShortcut(shortcut)
                any_actions = True
        if any_actions:
            menu.addSeparator()
        menu.addAction("Plugin Manager...", self.show_plugin_manager)
        menu.addAction("New Plugin from Template...", self.new_plugin_from_template)
        menu.addAction("Open Plugins Folder", self.open_plugins_folder)
        menu.addAction("Reload Plugins", self.reload_plugins)

    def _run_plugin_callback(self, callback) -> None:
        try:
            callback()
        except Exception as exc:
            QMessageBox.warning(self, "Plugin error", f"{exc.__class__.__name__}: {exc}")

    def reload_plugins(self) -> None:
        self.plugins.load_all()
        self._build_plugins_menu()
        loaded = sum(1 for p in self.plugins.plugins if p.loaded)
        self.status_label.setText(f"Plugins reloaded: {loaded} of {len(self.plugins.plugins)} loaded")

    def show_plugin_manager(self) -> None:
        lines = []
        for p in self.plugins.plugins:
            head = f"{'OK ' if p.loaded else 'FAILED '} {p.name} {p.version}".rstrip()
            lines.append(f"{head}\n    {p.path}")
            if p.description:
                lines.append(f"    {p.description}")
            if p.error:
                lines.append(f"    Error: {p.error}")
        body = "\n".join(lines) or "No plugins found."
        QMessageBox.information(
            self, "Plugin Manager", f"{body}\n\nPlugin folders:\n  {USER_PLUGIN_DIR}\n  " +
            "\n  ".join(str(d) for d in self.plugins.directories if d != USER_PLUGIN_DIR)
        )

    def new_plugin_from_template(self) -> None:
        name, ok = QInputDialog.getText(self, "New Plugin", "Plugin file name:", text="my_plugin")
        if not ok or not name.strip():
            return
        try:
            path = PluginManager.create_from_template(name)
        except Exception as exc:
            QMessageBox.warning(self, "New Plugin", str(exc))
            return
        self.text_editor().open_local(str(path))
        self.text_editor().show_and_raise()
        self.status_label.setText(f"Created {path}. Save it, then Plugins > Reload Plugins.")

    def open_plugins_folder(self) -> None:
        USER_PLUGIN_DIR.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(USER_PLUGIN_DIR)))

    def _build_menu_bar(self):
        menubar = self.menuBar()
        menubar.setNativeMenuBar(False)

        conn_menu = menubar.addMenu("&Connection")
        conn_menu.addAction("SSH...", self.connect_ssh_dialog)
        conn_menu.addAction("Telnet...", self.connect_telnet_dialog)
        conn_menu.addAction("Serial...", self.connect_serial_dialog)
        conn_menu.addAction("Raw TCP...", self.connect_raw)
        conn_menu.addSeparator()
        conn_menu.addAction("Disconnect", self.disconnect_current)

        script_menu = menubar.addMenu("&Scripting")
        script_menu.addAction("Run Script...", self.run_script)
        self.pause_script_btn = script_menu.addAction("\u23f8 Pause Script", self.toggle_pause_script)
        self.stop_script_btn = script_menu.addAction("\u23f9 Stop Script", self.stop_script)
        self.pause_script_btn.setEnabled(False)
        self.stop_script_btn.setEnabled(False)
        script_menu.addSeparator()
        script_menu.addAction("Multi-Script Suite...", self.open_playlist_dialog)

        view_menu = menubar.addMenu("&View")
        appearance = view_menu.addMenu("Appearance")
        appearance.addAction("Terminal typeface...", self.choose_terminal_font)
        appearance.addAction("Terminal font size...", self.choose_terminal_size)
        for key in ("foreground", "background"):
            appearance.addAction("Terminal " + key + "...", lambda checked=False, k=key: self.choose_terminal_color(k))
        shape_menu = appearance.addMenu("Cursor shape")
        shapes = QActionGroup(shape_menu)
        shapes.setExclusive(True)
        for shape in ("block", "line"):
            action = shape_menu.addAction(shape.title())
            action.setCheckable(True)
            shapes.addAction(action)
            action.setChecked(shape == self.settings.get("cursor_shape", "block"))
            action.triggered.connect(lambda checked, value=shape: self.preference("cursor_shape", value))
        self.highlight_action = view_menu.addAction("Terminal Syntax Highlighting", self.toggle_syntax_highlighting)
        self.highlight_action.setCheckable(True)
        self.highlight_action.setChecked(bool(self.settings.get("syntax_highlighting", True)))
        self.intercept_action = view_menu.addAction(
            "Open vi / vim / nano in Built-in Editor", self.toggle_editor_interception
        )
        self.intercept_action.setCheckable(True)
        self.intercept_action.setChecked(bool(self.settings.get("intercept_editors", False)))
        toggle_sidebar_action = view_menu.addAction("Show/Hide Sidebar", self.toggle_sidebar)
        toggle_sidebar_action.setShortcut("Ctrl+B")

        util_menu = menubar.addMenu("&Utility")
        util_menu.addAction("Files (SFTP Browser)...", self.open_sftp_dialog)
        util_menu.addAction("Text Editor...", self.open_text_editor)
        util_menu.addAction("Saved Profiles...", self.manage_profiles)
        util_menu.addSeparator()
        self.record_macro_action = util_menu.addAction("Record Actions | Macro...", self.open_macro_dialog)
        self.record_macro_action.setIcon(icons.record_icon(size=14))
        self.stop_macro_action = util_menu.addAction("Stop Macro Recording", self.stop_current_macro)
        self.stop_macro_action.setIcon(icons.stop_icon(size=14))
        self.stop_macro_action.setEnabled(False)
        self.macro_format_actions = {}
        format_menu = util_menu.addMenu("Macro Format")
        format_group = QActionGroup(self)
        format_group.setExclusive(True)
        for key, label in (("python", "Python script (.py)"), ("ttl", "Tera Term macro (.ttl)")):
            action = format_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(self.macro_format() == key)
            action.triggered.connect(lambda _checked, k=key: self.set_macro_format(k))
            format_group.addAction(action)
            self.macro_format_actions[key] = action
        util_menu.addSeparator()
        util_menu.addAction("Clear Terminal", self.clear_terminal)
        util_menu.addSeparator()
        self.start_logging_action = util_menu.addAction("Start Logging...", self.start_logging)
        self.pause_logging_action = util_menu.addAction("\u23f8 Pause Logging", self.toggle_pause_logging)
        self.stop_logging_action = util_menu.addAction("\u23f9 Stop Logging", self.stop_logging)
        self.pause_logging_action.setEnabled(False)
        self.stop_logging_action.setEnabled(False)

        ai_menu = menubar.addMenu("&AI")
        self.mcp_sharing = Sharing(self, ai_menu.addMenu("MCP Sharing"))
        # Single initialization for AI Assistant Dock Panel
        try:
            self.ai_dock = QDockWidget("AI Test Engineer", self)
            self.ai_panel = AIAssistantPanel(self)
            self.ai_dock.setWidget(self.ai_panel)
            self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.ai_dock)
            # Hidden at launch; open it from AI > AI Assistant Window.
            self.ai_dock.hide()

            ai_window_action = self.ai_dock.toggleViewAction()
            ai_window_action.setText("AI Assistant Window")
            ai_menu.addAction(ai_window_action)

            ai_menu.addAction("Manage Project RAG Memories...", lambda: RAGManagementDialog(self).exec())
            ai_menu.addAction("LLM Settings...", self.ai_panel.open_settings)

        except Exception as e:
            print(f"Failed to attach AI Dock Panel: {e}", file=sys.stderr)

        self._plugins_menu = menubar.addMenu("&Plugins")
        self._build_plugins_menu()

        help_menu = menubar.addMenu("&Help")
        help_menu.addAction("Sample Scripts && Templates...", lambda: SamplesDialog(self).exec())
        help_menu.addAction("Developer Info / About...", self._show_about)

    def _build_ui(self):
        self.apply_appearance()
        self._build_menu_bar()

        central = QWidget()
        self.setCentralWidget(central)
        grid = QGridLayout(central)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(0)
        grid.setColumnStretch(1, 1)
        grid.setRowStretch(0, 1)

        self.sidebar = QFrame()
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setFixedWidth(245)
        self.sidebar.setAutoFillBackground(True)
        sb_layout = QVBoxLayout(self.sidebar)
        sb_layout.setContentsMargins(14, 16, 14, 12)

        title_row = QHBoxLayout()
        title_lbl = QLabel("TERMINALS")
        title_lbl.setObjectName("SidebarTitle")
        title_font = QFont()
        title_font.setPointSize(12)
        title_font.setBold(True)
        title_lbl.setFont(title_font)
        title_row.addWidget(title_lbl, 1)

        self._sidebar_btn = QPushButton("\u276e")
        self._sidebar_btn.setObjectName("CollapseBtn")
        self._sidebar_btn.setFixedSize(24, 24)
        self._sidebar_btn.setFlat(True)
        set_hand_cursor(self._sidebar_btn)
        self._sidebar_btn.clicked.connect(self.toggle_sidebar)
        title_row.addWidget(self._sidebar_btn)
        sb_layout.addLayout(title_row)
        sb_layout.addSpacing(10)

        new_btn = QPushButton("+ New Terminal")
        new_btn.setObjectName("AccentBtn")
        new_btn.clicked.connect(lambda: self.new_terminal())
        sb_layout.addWidget(new_btn)

        rename_btn = QPushButton("Rename Selected")
        rename_btn.clicked.connect(self.rename_terminal)
        sb_layout.addWidget(rename_btn)

        close_btn = QPushButton("Close Selected")
        close_btn.setObjectName("DangerBtn")
        close_btn.clicked.connect(self.close_current_terminal)
        sb_layout.addWidget(close_btn)

        sb_layout.addSpacing(10)
        sessions_lbl = QLabel("OPEN SESSIONS")
        sessions_lbl.setObjectName("SidebarSubtitle")
        sb_layout.addWidget(sessions_lbl)
        self.session_list = QListWidget()
        self.session_list.setObjectName("SessionList")
        self.session_list.setFrameShape(QFrame.Shape.NoFrame)
        sb_layout.addWidget(self.session_list, 1)

        grid.addWidget(self.sidebar, 0, 0, 2, 1)

        self.content = QFrame()
        self.content.setObjectName("TerminalContent")
        content_layout = QVBoxLayout(self.content)
        content_layout.setContentsMargins(12, 8, 12, 4)

        header_row = QHBoxLayout()
        self.sidebar_show_btn = QToolButton()
        self.sidebar_show_btn.setObjectName("NewTabBtn")
        self.sidebar_show_btn.setText("\u276f")
        self.sidebar_show_btn.setFixedSize(28, 28)
        self.sidebar_show_btn.setToolTip("Show the sidebar (Ctrl+B)")
        self.sidebar_show_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sidebar_show_btn.clicked.connect(self.toggle_sidebar)
        self.sidebar_show_btn.hide()
        header_row.addWidget(self.sidebar_show_btn)
        self.header_label = QLabel("No terminal")
        header_font = QFont()
        header_font.setPointSize(12)
        header_font.setBold(True)
        self.header_label.setFont(header_font)
        header_row.addWidget(self.header_label)
        header_row.addStretch(1)
        self.rec_badge = QLabel("")
        self.rec_badge.setObjectName("RecBadge")
        self.rec_badge.setToolTip("Macro recording is on. Stop it from Utility > Stop Macro Recording.")
        self.rec_badge.hide()
        header_row.addWidget(self.rec_badge)
        self.script_status_label = QLabel("")
        self.script_status_label.setStyleSheet("color: #d99a2b; font-weight: bold; padding: 2px 8px;")
        header_row.addWidget(self.script_status_label)
        self.theme_icon = QToolButton()
        self.theme_icon.setObjectName("ThemeIcon")
        self.theme_icon.setAutoRaise(True)
        self.theme_icon.setFixedSize(28, 28)
        self.theme_icon.setIconSize(QSize(16, 16))
        self.theme_icon.setCursor(Qt.CursorShape.PointingHandCursor)
        self.theme_icon.clicked.connect(lambda: self.preference("light_mode", not self.settings.get("light_mode", False)))
        self._refresh_theme_icon()
        header_row.addWidget(self.theme_icon)
        content_layout.addLayout(header_row)

        self.tab_bar = QTabBar()
        self.tab_bar.setExpanding(False)
        self.tab_bar.setTabsClosable(True)
        self.tab_bar.setMovable(True)
        self.tab_bar.currentChanged.connect(self._on_tab_changed)
        self.tab_bar.tabCloseRequested.connect(self._on_tab_closed)
        self.tab_bar.tabBarDoubleClicked.connect(self._begin_tab_rename)
        self.tab_bar.setToolTip("Double-click a tab to rename it")

        tab_row = QHBoxLayout()
        tab_row.setContentsMargins(0, 0, 0, 0)
        tab_row.setSpacing(0)
        tab_row.addWidget(self.tab_bar, 0, Qt.AlignmentFlag.AlignBottom)
        self.new_tab_btn = QToolButton()
        self.new_tab_btn.setObjectName("NewTabBtn")
        self.new_tab_btn.setIcon(icons.plus_icon(size=14))
        self.new_tab_btn.setIconSize(QSize(14, 14))
        self.new_tab_btn.setFixedSize(28, 28)
        self.new_tab_btn.setToolTip("New terminal (Ctrl+Shift+T)")
        self.new_tab_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_tab_btn.clicked.connect(lambda: self.new_terminal())
        tab_row.addWidget(self.new_tab_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        tab_row.addStretch(1)
        content_layout.addLayout(tab_row)

        self.stack = QStackedWidget()
        content_layout.addWidget(self.stack, 1)

        grid.addWidget(self.content, 0, 1)

        self.status_label = QLabel("Ready")
        self.status_label.setObjectName("StatusBar")
        self.status_label.setAutoFillBackground(True)
        grid.addWidget(self.status_label, 1, 1)

    def _on_tab_changed(self, index):
        session = self.tab_bar.tabData(index) if index >= 0 else None
        if session is not None:
            self.select_session(session)

    def _on_tab_closed(self, index):
        session = self.tab_bar.tabData(index)
        if session is not None:
            self.close_session(session)

    def _close_tab_for(self, session) -> None:
        if session in self.sessions:
            self.close_session(session)

    def _tab_index_for_session(self, session) -> int:
        for i in range(self.tab_bar.count()):
            if self.tab_bar.tabData(i) is session:
                return i
        return -1

    def _sync_tabs(self):
        self.tab_bar.blockSignals(True)
        while self.tab_bar.count() > 0:
            self.tab_bar.removeTab(0)
        for s in self.sessions:
            idx = self.tab_bar.addTab(self._tab_title(s))
            self.tab_bar.setTabData(idx, s)
            # Our own close button: the stock Qt icon is blurry/invisible on the dark theme.
            # Look the tab up at click time because tabs can be dragged to a new position.
            button = CloseButton(tooltip=f"Close {s.name}")
            button.clicked.connect(lambda _c=False, sess=s: self._close_tab_for(sess))
            self.tab_bar.setTabButton(idx, QTabBar.ButtonPosition.RightSide, button)
        if self.active_session is not None:
            idx = self._tab_index_for_session(self.active_session)
            if idx != -1:
                self.tab_bar.setCurrentIndex(idx)
        self.tab_bar.blockSignals(False)

    @staticmethod
    def _tab_title(session) -> str:
        return ("\u25cf " if session.recorder else "") + session.name

    def _begin_tab_rename(self, index: int) -> None:
        """Double-click on a tab: rename it in place."""
        session = self.tab_bar.tabData(index) if index >= 0 else None
        if session is None:
            return
        editor = InlineRenameEdit(self.tab_bar, session.name)
        editor.setGeometry(self.tab_bar.tabRect(index).adjusted(4, 3, -26, -3))
        editor.committed.connect(lambda text, sess=session: self._finish_tab_rename(sess, text))
        editor.show()
        editor.setFocus()
        editor.selectAll()
        self._tab_rename_editor = editor

    def _finish_tab_rename(self, session, text: str) -> None:
        if not text or session not in self.sessions or text == session.name:
            return
        session.name = text
        self._update_tab_text(session)
        self.select_session(session)
        self.refresh_session_list()

    def _update_tab_text(self, session):
        idx = self._tab_index_for_session(session)
        if idx != -1:
            self.tab_bar.setTabText(idx, self._tab_title(session))
            button = self.tab_bar.tabButton(idx, QTabBar.ButtonPosition.RightSide)
            if button is not None:
                button.setToolTip(f"Close {session.name}")

    def new_terminal(self, name: str | None = None) -> TerminalSession:
        idx = len(self.sessions) + 1
        t_name = name if (name and isinstance(name, str)) else f"Terminal {idx}"

        frame = QWidget()
        frame_layout = QHBoxLayout(frame)
        frame_layout.setContentsMargins(10, 10, 10, 10)
        frame_layout.setSpacing(2)
        terminal = TerminalWidget(self)
        self.style_terminal(terminal)
        frame_layout.addWidget(terminal, 1)
        frame_layout.addWidget(terminal.create_history_bar(frame))

        session = TerminalSession(app=self, name=t_name, frame=frame, terminal=terminal)
        session.highlight = bool(self.settings.get("syntax_highlighting", True))
        terminal.session = session

        self.sessions.append(session)
        self.stack.addWidget(frame)
        self.select_session(session)
        session.append("\r\n[New terminal. Use SSH, Telnet or Serial, then type directly here.]\r\n")
        session.render()
        self.refresh_session_list()
        session._resize_job = self.after(150, lambda: self._apply_resize(session))
        return session

    def get_session_by_name(self, name: str) -> TerminalSession | None:
        for s in self.sessions:
            if s.name == name:
                return s
        for s in self.sessions:
            if s.name.lower() == name.lower():
                return s
        return None

    def select_session_by_name(self, name: str) -> TerminalSession | None:
        s = self.get_session_by_name(name)
        if s:
            self.select_session(s)
            return s
        return None

    def close_session_by_name(self, name: str) -> None:
        s = self.get_session_by_name(name)
        if s:
            self.close_session_direct(s)

    def rename_terminal_by_name(self, current_name: str, new_name: str) -> bool:
        s = self.get_session_by_name(current_name)
        if s and new_name:
            s.name = new_name
            self._update_tab_text(s)
            self.select_session(s)
            self.refresh_session_list()
            return True
        return False

    def close_session_direct(self, s: TerminalSession):
        if self.mcp_sharing.session is s:
            self.mcp_sharing.stop()
        if s.recorder is not None:
            # Don't lose a recording because its tab was closed: hand it to the editor unsaved.
            self.stop_macro_recording(s, ask_to_save=False)
        job = getattr(s, "_resize_job", None)
        if job:
            self.after_cancel(job)
            s._resize_job = None
        s.close()
        if s in self.sessions:
            self.sessions.remove(s)
        if self.active_session is s:
            self.active_session = None
        try:
            self.stack.removeWidget(s.frame)
            s.frame.deleteLater()
        except Exception:
            pass
        if self.sessions:
            self.select_session(self.sessions[-1])
        else:
            self.header_label.setText("No terminal")
        self.refresh_session_list()

    def has_selection(self, session: TerminalSession) -> bool:
        try:
            return session.terminal.textCursor().hasSelection()
        except Exception:
            return False

    def compute_terminal_size(self, session: TerminalSession) -> tuple[int, int]:
        text_widget = session.terminal
        # Measure with fractional precision: a glyph is often e.g. 7.8 px wide, and rounding that
        # down to 7 made every row longer than the view, so text ran past the right edge.
        fm = QFontMetricsF(text_widget.font())
        char_width = max(fm.horizontalAdvance("0" * 100) / 100.0, 1.0)
        block = text_widget.document().firstBlock()
        measured = text_widget.document().documentLayout().blockBoundingRect(block).height()
        line_height = max(measured, fm.height(), 1.0)

        padding_px = 2 * text_widget.document().documentMargin()
        widget_width = max(text_widget.viewport().width() - padding_px, char_width)
        widget_height = max(text_widget.viewport().height() - padding_px, line_height)

        cols = max(min(int(widget_width // char_width), 300), 20)
        rows = max(min(int(widget_height // line_height), 120), 5)
        return cols, rows

    def on_terminal_resize(self, session: TerminalSession):
        job = getattr(session, "_resize_job", None)
        if job:
            self.after_cancel(job)
        session._resize_job = self.after(250, lambda: self._apply_resize(session))

    def _apply_resize(self, session: TerminalSession):
        session._resize_job = None
        if session not in self.sessions or not session._widget_alive():
            return
        try:
            cols, rows = self.compute_terminal_size(session)
            session.resize(cols, rows)  # also announces the size to the remote side if needed
        except Exception:
            pass

    def handle_terminal_click(self, session: TerminalSession, event):
        self.select_session(session)

    def handle_mousewheel(self, session: TerminalSession, event) -> None:
        if self.active_session is not session:
            self.select_session(session)
        session.terminal.scroll_wheel(event)

    def handle_terminal_key(self, session: TerminalSession, event) -> bool:
        key = event.key()
        modifiers = event.modifiers()
        ctrl = bool(modifiers & Qt.KeyboardModifier.ControlModifier)
        shift = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)

        control = bracket_control(event)
        if control is not None and session.connection:
            if control == "\x1d" and getattr(session.connection, "label", "") == "Telnet":
                session.close()
                session.append("\r\nTelnet disconnected (Ctrl+]).\r\n")
                session.render()
                self.refresh_session_list()
            else:
                # A nested telnet client (e.g. over SSH) owns its own escape prompt.
                session.typed_line_dirty = True
                session.send(control)
            return True

        text = event.text()
        letter = chr(key).lower() if Qt.Key.Key_A <= key <= Qt.Key.Key_Z else None

        non_scroll_keys = {Qt.Key.Key_Shift, Qt.Key.Key_Control, Qt.Key.Key_Alt, Qt.Key.Key_Meta}
        browsing = shift and key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown)
        if session.scroll_offset and key not in non_scroll_keys and not browsing:
            session.scroll_offset = 0
            session.render()

        if ctrl and shift and letter == "c":
            self.copy_selection(session)
            return True
        if ctrl and shift and letter == "x":
            self.cut_selection(session)
            return True
        if ctrl and shift and letter == "v":
            self.paste_to_terminal(session)
            return True
        if ctrl and shift and letter == "t":
            self.new_terminal()
            return True

        if shift and key == Qt.Key.Key_PageUp:
            session.scroll_history(session.rows - 2)
            return True
        if shift and key == Qt.Key.Key_PageDown:
            session.scroll_history(-(session.rows - 2))
            return True

        if session.connection:
            if ctrl and not shift:
                if letter == "c" and self.has_selection(session):
                    self.copy_selection(session)
                    return True
                ctrl_map = {chr(c + 96): chr(c) for c in range(1, 27)}
                if letter and letter in ctrl_map:
                    self._track_control_key(session, ctrl_map[letter])
                    session.send(ctrl_map[letter])
                    return True

            if key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
                session.typed_line_dirty = True
            prefix = "\x1bO" if (1 << 5) in session.screen.mode else "\x1b["
            if key == Qt.Key.Key_Left:
                session.send(prefix + "D")
                return True
            if key == Qt.Key.Key_Right:
                session.send(prefix + "C")
                return True
            if key == Qt.Key.Key_Up:
                session.send(prefix + "A")
                return True
            if key == Qt.Key.Key_Down:
                session.send(prefix + "B")
                return True

            if key == Qt.Key.Key_Backspace:
                # Remote line discipline owns editing, including wrapped history and editors.
                session.typed_line = session.typed_line[:-1]
                session.send("\x7f")
                return True

            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if self._on_enter_pressed(session):
                    return True
                session.send("\r")
                session.awaiting_prompt = True
                return True

            special = {
                Qt.Key.Key_Tab: "\t",
                Qt.Key.Key_Escape: "\x1b",
                Qt.Key.Key_Delete: "\x1b[3~",
                Qt.Key.Key_Home: "\x1b[H",
                Qt.Key.Key_End: "\x1b[F",
                Qt.Key.Key_PageUp: "\x1b[5~",
                Qt.Key.Key_PageDown: "\x1b[6~",
            }
            if key in special:
                session.typed_line_dirty = True
                session.send(special[key])
                return True

            if text and len(text) == 1 and ord(text) >= 32:
                session.typed_line += text
                session.send(text)
                return True

            return True

        if ctrl and not shift and letter == "c":
            if self.has_selection(session):
                self.copy_selection(session)
            return True
        if ctrl and not shift and letter == "x":
            if self.has_selection(session):
                self.cut_selection(session)
            return True
        if ctrl and not shift and letter == "v":
            self.paste_to_terminal(session)
            return True
        if key == Qt.Key.Key_Backspace:
            session.append("\b \b")
            session.render()
            return True
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            session.append("\r\n")
            session.render()
            return True
        if text and len(text) == 1 and ord(text) >= 32:
            session.append(text)
            session.render()
            return True
        return True

    def copy_selection(self, session: TerminalSession):
        try:
            text = session.terminal.textCursor().selectedText().replace("\u2029", "\n")
            QApplication.clipboard().setText(text)
        except Exception:
            pass

    def cut_selection(self, session: TerminalSession):
        self.copy_selection(session)

    def paste_to_terminal(self, session: TerminalSession):
        try:
            text = QApplication.clipboard().text()
            if session.connection:
                self._track_pasted_text(session, text)
                session.send(text)
            else:
                session.append(text)
                session.render()
        except Exception:
            pass

    def show_context_menu(self, session: TerminalSession, event):
        self.select_session(session)
        has_sel = self.has_selection(session)

        menu = QMenu(self)
        copy_act = menu.addAction("Copy")
        copy_act.setEnabled(has_sel)
        cut_act = menu.addAction("Cut")
        cut_act.setEnabled(has_sel)
        paste_act = menu.addAction("Paste")
        menu.addSeparator()
        select_all_act = menu.addAction("Select All")

        try:
            global_pos = event.globalPos()
        except AttributeError:
            global_pos = session.terminal.mapToGlobal(event.pos())

        chosen = menu.exec(global_pos)
        if chosen is copy_act:
            self.copy_selection(session)
        elif chosen is cut_act:
            self.cut_selection(session)
        elif chosen is paste_act:
            self.paste_to_terminal(session)
        elif chosen is select_all_act:
            self.select_all(session)

    def select_all(self, session: TerminalSession):
        try:
            session.terminal.selectAll()
        except Exception:
            pass

    def select_session(self, session: TerminalSession):
        if self.active_session is not session:
            self.active_session = session
            self.stack.setCurrentWidget(session.frame)
            session.terminal.setFocus()
            self._highlight_session_list()
            idx = self._tab_index_for_session(session)
            if idx != -1 and self.tab_bar.currentIndex() != idx:
                self.tab_bar.blockSignals(True)
                self.tab_bar.setCurrentIndex(idx)
                self.tab_bar.blockSignals(False)

        self.header_label.setText(self._status_text(session))
        self._update_script_status_ui(session)
        self._update_logging_menu_ui(session)
        self._update_recording_ui(session)

    def _highlight_session_list(self):
        for s, item in self.session_list_rows.items():
            row_widget = self.session_list.itemWidget(item)
            if row_widget is not None:
                if s is self.active_session:
                    row_widget.setAutoFillBackground(True)
                    row_widget.setStyleSheet(
                        "background-color: palette(highlight); color: palette(highlighted-text);"
                    )
                else:
                    row_widget.setAutoFillBackground(False)
                    row_widget.setStyleSheet("background-color: transparent;")

    def refresh_session_list(self):
        self.session_list.clear()
        self.session_list_rows.clear()
        self._sync_tabs()
        for s in self.sessions:
            item = QListWidgetItem()
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(2, 2, 2, 2)

            label = _SessionLabel(self, s, s.name)
            row_layout.addWidget(label, 1)

            close_btn = CloseButton(tooltip=f"Close {s.name}")
            close_btn.clicked.connect(lambda _c=False, sess=s: self.close_session(sess))
            row_layout.addWidget(close_btn)

            hint = row.sizeHint()
            item.setSizeHint(QSize(hint.width(), max(hint.height(), 44)))
            self.session_list.addItem(item)
            self.session_list.setItemWidget(item, row)
            self.session_list_rows[s] = item

        self._highlight_session_list()

    def current_session(self) -> TerminalSession | None:
        return self.active_session

    def _status_text(self, s: TerminalSession) -> str:
        if s.log_enabled:
            log_state = "PAUSED" if s.log_paused else "ON"
        else:
            log_state = "OFF"
        base = f"{s.name}  \u00b7  {s.connected_label}  \u00b7  Logging: {log_state}"
        base += "  ·  " + self.mcp_sharing.header(s)
        if s.recorder is not None:
            base += "  \u00b7  Macro: REC"
        if s.scroll_offset:
            base += f"  \u00b7  Scrollback ({s.scroll_offset} lines back)"
        return base

    def connect_raw(self):
        profiles = self.settings.get("raw_profiles", {})
        name, ok = QInputDialog.getItem(self, "Raw TCP (unencrypted)", "Saved profile or new name:", sorted(profiles), 0, True)
        if not ok or not name.strip():
            return
        prev = profiles.get(name, {})
        host, ok = QInputDialog.getText(self, "Raw TCP", "Host:", text=prev.get("host", ""))
        if not ok or not host.strip():
            return
        port, ok = QInputDialog.getInt(self, "Raw TCP", "Port:", prev.get("port", 23), 1, 65535)
        if not ok:
            return
        self.settings.set("raw_profiles", {**profiles, name: {"host": host.strip(), "port": port}})
        self.connect_session(self.current_session() or self.new_terminal(), RawConnection(host.strip(), port), f"Raw TCP {host}:{port}")

    def style_terminal(self, widget):
        font = widget.font()
        family = self.settings.get("terminal_family")
        if family and family in QFontDatabase.families():
            font.setFamily(family)
        font.setPointSize(int(self.settings.get("terminal_points", 14)))
        widget.setFont(font)
        fg, bg = terminal_colors(self.settings)
        widget.setStyleSheet(f"QPlainTextEdit#TerminalView {{ background:{bg}; color:{fg}; }}")

    def _refresh_theme_icon(self):
        light = self.settings.get("light_mode", False)
        action = "Switch to dark mode" if light else "Switch to light mode"
        self.theme_icon.setIcon(icons.theme_icon(light))
        self.theme_icon.setToolTip(action)
        self.theme_icon.setAccessibleName(action)

    def apply_appearance(self):
        light = bool(self.settings.get("light_mode", False))
        app = QApplication.instance()
        apply_selected_theme(app, light)
        if hasattr(self, "theme_icon"):
            self._refresh_theme_icon()
        for session in self.sessions:
            self.style_terminal(session.terminal)
            session._formats_ready = False
            self._apply_resize(session)
            session.render()

    def preference(self, key, value):
        self.settings.set(key, value)
        self.apply_appearance()

    def choose_terminal_font(self):
        families = sorted(f for f in QFontDatabase.families() if QFontDatabase.isFixedPitch(f))
        if not families:
            return
        value = self.settings.get("terminal_family")
        selected, ok = QInputDialog.getItem(self, "Terminal", "Fixed-width font:", families,
                                            families.index(value) if value in families else 0, False)
        if ok:
            self.preference("terminal_family", selected)

    def choose_terminal_size(self):
        size, ok = QInputDialog.getInt(self, "Terminal", "Font size (points):", self.settings.get("terminal_points", 14), 6, 48)
        if ok:
            self.preference("terminal_points", size)

    def choose_terminal_color(self, key):
        fg, bg = terminal_colors(self.settings)
        value = bg if key == "background" else fg
        color = QColorDialog.getColor(QColor(value), self, "Terminal " + key)
        if color.isValid():
            self.preference(key, color.name())

    def connect_ssh_dialog(self, *_signal_args, profile: str | None = None):
        s = self.current_session() or self.new_terminal()
        d = SSHDialog(self, profile=profile)
        if d.exec() != QDialog.DialogCode.Accepted or not d.result:
            return
        if d.result["save"]:
            pn = d.result["profile_name"] or f"{d.result['username']}@{d.result['host']}:{d.result['port']}"
            self.profile_store.upsert(
                pn, {k: d.result[k] for k in ("host", "username", "port", "identity", "gss", "term") if k in d.result}
            )
        conn = SSHConnection(
            host=d.result["host"],
            username=d.result["username"],
            password=d.result["password"],
            passphrase=d.result.get("passphrase"), identity=d.result.get("identity"), gss=d.result.get("gss", False), term=d.result.get("term", "xterm"),
            port=d.result["port"],
            look_for_keys=not bool(d.result["password"] or d.result.get("identity")),
            allow_agent=not bool(d.result["password"] or d.result.get("identity")),
        )
        self.connect_session(s, conn, f"SSH {d.result['host']}")

    def connect_serial_dialog(self):
        s = self.current_session() or self.new_terminal()
        d = SerialDialog(self)
        if d.exec() == QDialog.DialogCode.Accepted and d.result:
            self.connect_session(
                s,
                SerialConnection(d.result["port"], d.result["baud"]),
                f"Serial {d.result['port']} @ {d.result['baud']}",
            )

    def connect_telnet_dialog(self, *_signal_args, profile: str | None = None):
        s = self.current_session() or self.new_terminal()
        d = TelnetDialog(self, profile=profile)
        if d.exec() != QDialog.DialogCode.Accepted or not d.result:
            return
        if d.result["save"]:
            pn = d.result["profile_name"] or f"{d.result['host']}:{d.result['port']}"
            self.telnet_profile_store.upsert(pn, {"host": d.result["host"], "port": d.result["port"]})
        self.connect_session(s, TelnetConnection(d.result["host"], d.result["port"]), f"Telnet {d.result['host']}")

    def _confirm_host(self, session, host, algorithm, fingerprint):
        completed = threading.Event()
        accepted = []
        def prompt():
            try:
                if session not in self.sessions:
                    return
                box = QMessageBox(self)
                box.setIcon(QMessageBox.Icon.Question)
                box.setTextFormat(Qt.TextFormat.PlainText)
                box.setWindowTitle("Verify SSH server")
                box.setText(f"First connection to {host}\n\nHost key: {algorithm}\n{fingerprint}\n\nCompare this fingerprint with your administrator’s copy before trusting it.")
                trust = box.addButton("Trust and connect", QMessageBox.ButtonRole.AcceptRole)
                cancel = box.addButton(QMessageBox.StandardButton.Cancel)
                box.setDefaultButton(cancel)
                box.setEscapeButton(cancel)
                box.exec()
                accepted.append(box.clickedButton() is trust and session in self.sessions)
            finally:
                completed.set()
        self.after(0, prompt)
        completed.wait()
        return bool(accepted and accepted[0])

    def connect_session(self, s: TerminalSession, conn: BaseConnection, label: str):
        if s.connection:
            s.close()
        s.connecting = True
        s.remote_size = None
        try:
            # open the remote terminal at the size actually shown
            cols, rows = self.compute_terminal_size(s)
            s.resize(cols, rows)
        except Exception:
            pass
        conn.initial_size = (s.cols, s.rows)
        if isinstance(conn, SSHConnection):
            conn.confirm_host = lambda host, kind, fp: self._confirm_host(s, host, kind, fp)

        def worker():
            try:
                conn.start(s.incoming)
                if s not in self.sessions:  # tab was closed while we were connecting
                    conn.close()
                    return
                # Publish the connection only once it is usable. Assigning it earlier
                # let keystrokes typed during the handshake hit a half-open channel,
                # raise, and tear the brand-new connection down.
                s.connection = conn
                s.remote_size = conn.initial_size if getattr(conn, "label", "") == "SSH" else None
                s.connected_label = label
                s.connection_lost_notified = False
                s.incoming.put(f"\r\n[Active: {label}]\r\n")
                s.awaiting_prompt = True
                self.after(300, lambda: self._apply_resize(s))
            except Exception as exc:
                error_text = str(exc)
                try:
                    conn.close()  # release sockets / paramiko transport threads
                except Exception:
                    pass
                s.connection, s.connected_label = None, "Disconnected"
                s.incoming.put(f"\r\n[Connection failed: {error_text}]\r\n")
                self.after(0, lambda: self.select_session(s) if s in self.sessions else None)
                self.after(
                    0,
                    lambda: QMessageBox.critical(
                        self, "Connection Failed", f"Could not establish {label}.\n\n{error_text}"
                    ),
                )
            finally:
                s.connecting = False

        threading.Thread(target=worker, daemon=True).start()
        self.status_label.setText(f"Connecting: {label}")
        self.after(200, lambda: self.select_session(s) if s in self.sessions else None)

    def _show_about(self):
        QMessageBox.about(
            self,
            "About Modern Multi Terminal",
            "<b>Modern Multi Terminal</b><br>SSH / Serial / Telnet terminal with scripting "
            "(Python + Tera Term macros), SFTP and an AI assistant that can use Ollama, "
            "hosted LLM APIs or a local GGUF model.<br><br>"
            "Engineered by Aby Shergill &middot; BSD License<br>"
            "<a href='https://github.com/abyshergill/modern_multi_terminal'>github.com/abyshergill/modern_multi_terminal</a>",
        )

    def disconnect_current(self):
        s = self.current_session()
        if s:
            s.close()
            s.append("\r\n[Disconnected]\r\n")
            s.render()
            self.select_session(s)

    def rename_terminal(self):
        s = self.current_session()
        if not s:
            return
        d = RenameDialog(self, s.name)
        if d.exec() == QDialog.DialogCode.Accepted and d.result:
            s.name = d.result
            self._update_tab_text(s)
            self.select_session(s)
            self.refresh_session_list()

    def close_current_terminal(self):
        if self.current_session():
            self.close_session(self.current_session())

    def close_session(self, s: TerminalSession):
        if QMessageBox.question(self, "Close terminal", f"Close {s.name}?") != QMessageBox.StandardButton.Yes:
            return
        self.close_session_direct(s)

    def start_logging(self):
        s = self.current_session()
        if not s:
            QMessageBox.warning(self, "No Terminal", "Open terminal first.")
            return
        if s.log_enabled:
            QMessageBox.information(
                self,
                "Already logging",
                f"'{s.name}' is already logging to a file. Stop it first to start a new one.",
            )
            return
        sn = re.sub(r"[^A-Za-z0-9_.-]+", "_", s.name).strip("_") or "terminal"
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        default_name = f"{sn}_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}.log"
        p, _ = QFileDialog.getSaveFileName(
            self, "Save Log", str(LOG_DIR / default_name), "Logs (*.log);;All Files (*.*)"
        )
        if p:
            s.enable_custom_logging(Path(p))
            self.select_session(s)

    def toggle_pause_logging(self):
        s = self.current_session()
        if not s or not s.log_enabled:
            return
        if s.log_paused:
            s.resume_logging()
        else:
            s.pause_logging()
        self.select_session(s)

    def stop_logging(self):
        s = self.current_session()
        if not s or not s.log_enabled:
            return
        s.disable_logging()
        self.select_session(s)

    def _update_logging_menu_ui(self, s: TerminalSession) -> None:
        if s.log_enabled:
            self.start_logging_action.setEnabled(False)
            self.pause_logging_action.setEnabled(True)
            self.pause_logging_action.setText("\u25b6 Resume Logging" if s.log_paused else "\u23f8 Pause Logging")
            self.stop_logging_action.setEnabled(True)
        else:
            self.start_logging_action.setEnabled(True)
            self.pause_logging_action.setEnabled(False)
            self.pause_logging_action.setText("\u23f8 Pause Logging")
            self.stop_logging_action.setEnabled(False)

    def open_playlist_dialog(self):
        if not self.sessions:
            self.new_terminal()
        MultiScriptDialog(self)

    def open_sftp_dialog(self):
        s = self.current_session()
        if not s or not s.connection or s.connection.label != "SSH":
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle("SSH required")
            box.setText("The Files browser requires an active SSH connection.")
            login_btn = box.addButton("SSH Login", QMessageBox.ButtonRole.AcceptRole)
            box.addButton(QMessageBox.StandardButton.Ok)
            box.exec()
            if box.clickedButton() is login_btn:
                self.connect_ssh_dialog()
            return
        SFTPBrowserDialog(self, s)

    def handle_text_drop(self, session: TerminalSession, text: str):
        if not text:
            return
        self.select_session(session)
        if session.connection:
            self._track_pasted_text(session, text)
            session.send(text)
        else:
            session.append(text)
            session.render()

    def handle_file_drop(self, session: TerminalSession, event):
        if not (session.connection and session.connection.label == "SSH"):
            QMessageBox.warning(self, "SSH required", "Drag-and-drop upload requires an active SSH connection.")
            return
        try:
            paths = [url.toLocalFile() for url in event.mimeData().urls() if url.toLocalFile()]
        except Exception:
            paths = []
        if not paths:
            return

        def worker():
            try:
                sftp = get_active_sftp(session)
                remote_home = sftp.normalize(".")
            except Exception as exc:
                session.incoming.put(f"\r\n[Upload failed: could not open SFTP session: {exc}]\r\n")
                return
            for local_path in paths:
                name = Path(local_path).name
                remote_path = posixpath.join(remote_home.rstrip("/") or "/", name)
                try:
                    session.incoming.put(f"\r\n[Uploading {name} -> {remote_path} ...]\r\n")
                    sftp.put(local_path, remote_path)
                    session.incoming.put(f"\r\n[Upload complete: {name}]\r\n")
                except Exception as exc:
                    session.incoming.put(f"\r\n[Upload failed for {name}: {exc}]\r\n")

        threading.Thread(target=worker, daemon=True).start()

    def clear_terminal(self):
        s = self.current_session()
        if s:
            s.clear_screen()

    def run_script(self):
        s = self.current_session()
        if not s:
            return
        if s.script_running:
            QMessageBox.warning(
                self,
                "Script already running",
                f"'{s.script_name}' is already running on this terminal. Stop it first, or switch to another terminal.",
            )
            return
        p, _ = QFileDialog.getOpenFileName(self, "Select Script", "", "Scripts (*.ttl *.py);;All Files (*.*)")
        if p:
            threading.Thread(
                target=self._run_ttl if p.lower().endswith(".ttl") else self._run_python,
                args=(s, p),
                daemon=True,
            ).start()

    def _run_ttl(self, s: TerminalSession, p: str):
        s.start_script(Path(p).name)
        try:
            self.after(0, lambda: self.status_label.setText(f"Running TTL: {p}"))
            TeraTermMacroRunner(self, s).run_file(p)
            self.after(0, lambda: self.status_label.setText(f"TTL completed: {Path(p).name}"))
        except ScriptStopped:
            s.incoming.put("\r\n[TTL stopped by user]\r\n")
        except Exception as exc:
            s.incoming.put(f"\r\n[TTL error: {exc}]\r\n")
        finally:
            s.finish_script()

    def _run_python(
        self,
        s: TerminalSession,
        p: str,
        script_name: str | None = None,
        already_started: bool = False,
    ):
        if not already_started:
            s.start_script(script_name or Path(p).name)
        elif script_name:
            s.script_name = script_name
        try:
            self.after(0, lambda: self.status_label.setText(f"Running Python: {p}"))
            execute_python_script_sync(s, p)
            self.after(0, lambda: self.status_label.setText(f"Python completed: {Path(p).name}"))
        except ScriptStopped:
            s.incoming.put("\r\n[Python script stopped by user]\r\n")
        except Exception as exc:
            s.incoming.put(f"\r\n[Python error: {exc}]\r\n")
        finally:
            s.finish_script()

    def run_ai_automation(
        self,
        s: TerminalSession,
        code: str,
        script_name: str = "AI Terminal Action",
        on_complete=None,
    ) -> bool:
        """Run validated AI-generated app actions through the normal Python script engine."""
        if s not in self.sessions:
            return False
        if s.script_running:
            s.incoming.put(f"\r\n[AI action not started: {s.script_name} is already running]\r\n")
            return False

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".py", prefix="ai_terminal_action_", delete=False, encoding="utf-8"
        ) as script_file:
            script_file.write(code)
            script_path = script_file.name

        output_offsets = {session: len(session.recv_buffer) for session in self.sessions}
        s.start_script(script_name)

        def worker():
            try:
                self._run_python(s, script_path, script_name=script_name, already_started=True)
            finally:
                try:
                    Path(script_path).unlink(missing_ok=True)
                except OSError:
                    pass
                if on_complete:
                    self.after(0, lambda: self._finish_ai_automation(output_offsets, on_complete))

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _finish_ai_automation(self, output_offsets: dict[TerminalSession, int], on_complete) -> None:
        """Flush terminal queues, then return all output generated by an AI script."""
        self.poll_queues()
        outputs = []
        for session in list(self.sessions):
            start = output_offsets.get(session, 0)
            content = session.recv_buffer
            new_content = content[start:] if len(content) >= start else content
            if new_content.strip():
                outputs.append(f"[{session.name}]\n{new_content.strip()}")
        on_complete("\n\n".join(outputs))

    def manage_profiles(self):
        ProfilesDialog(self, self.profile_store, self.telnet_profile_store).exec()

    def poll_queues(self):
        for s in list(self.sessions):
            got_data = False
            while True:
                try:
                    data = s.incoming.get_nowait()
                except queue.Empty:
                    break
                got_data = True
                try:
                    s.append(data)
                except Exception as exc:
                    print(f"[append() error on '{s.name}']: {exc}", file=sys.stderr)

            if got_data:
                try:
                    s.render()
                except Exception as exc:
                    print(f"[render() error on '{s.name}']: {exc}", file=sys.stderr)

            if s.awaiting_prompt:
                s.prompt_row = s.screen.cursor.y
                s.prompt_col = s.screen.cursor.x
                s.awaiting_prompt = False

            if s is self.active_session:
                self.header_label.setText(self._status_text(s))
                self._update_script_status_ui(s)
                self._update_logging_menu_ui(s)
                self._update_recording_ui(s)

    def _update_script_status_ui(self, s: TerminalSession) -> None:
        if s.script_running:
            paused = not s.script_pause_event.is_set()
            state = "PAUSED" if paused else "RUNNING"
            self.script_status_label.setText(f"\u23f3 Script {state}: {s.script_name}")
            self.pause_script_btn.setEnabled(True)
            self.pause_script_btn.setText("\u25b6 Resume" if paused else "\u23f8 Pause Script")
            self.stop_script_btn.setEnabled(True)
        else:
            self.script_status_label.setText("")
            self.pause_script_btn.setEnabled(False)
            self.pause_script_btn.setText("\u23f8 Pause Script")
            self.stop_script_btn.setEnabled(False)

    def toggle_pause_script(self):
        s = self.current_session()
        if s and s.script_running:
            s.toggle_pause_script()
            self._update_script_status_ui(s)

    def stop_script(self):
        s = self.current_session()
        if s and s.script_running:
            s.request_stop_script()

    # --- preferences ---------------------------------------------------------------
    def toggle_syntax_highlighting(self, checked: bool | None = None) -> None:
        enabled = self.highlight_action.isChecked() if checked is None else bool(checked)
        self.settings.set("syntax_highlighting", enabled)
        for s in self.sessions:
            s.highlight = enabled
            s.render()

    def toggle_editor_interception(self, checked: bool | None = None) -> None:
        enabled = self.intercept_action.isChecked() if checked is None else bool(checked)
        self.settings.set("intercept_editors", enabled)

    # --- built-in text editor ----------------------------------------------------------
    def text_editor(self):
        if self._text_editor is None:
            from gui.text_editor import TextEditorWindow

            self._text_editor = TextEditorWindow(self, self.settings)
        return self._text_editor

    def open_text_editor(self) -> None:
        editor = self.text_editor()
        if not editor.documents:
            editor.new_document()
        editor.show_and_raise()

    # --- typed-line tracking ---------------------------------------------------------
    def _track_control_key(self, session: TerminalSession, char: str) -> None:
        if char == "\x15":  # Ctrl+U clears the line
            session.typed_line, session.typed_line_dirty = "", False
            return
        if char in ("\x03", "\x04", "\x1a", "\x1c", "\x0c"):
            if session.recorder is not None and not session.alt_screen_active:
                session.recorder.record_keys(char)
            if char != "\x0c":
                session.typed_line, session.typed_line_dirty = "", False
            return
        session.typed_line_dirty = True  # Ctrl+A/E/W/R ... edit the line in ways we don't model

    def _track_pasted_text(self, session: TerminalSession, text: str) -> None:
        pieces = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        for complete in pieces[:-1]:
            session.typed_line += complete
            if session.recorder is not None and not session.alt_screen_active:
                command = session.typed_line if not session.typed_line_dirty else extract_command(
                    self._cursor_line(session)
                )
                session.recorder.record_line(command, where=extract_prompt(self._cursor_line(session)))
            session.typed_line, session.typed_line_dirty = "", False
        session.typed_line += pieces[-1]

    @staticmethod
    def _cursor_line(session: TerminalSession) -> str:
        try:
            return session.screen.display[session.screen.cursor.y]
        except Exception:
            return ""

    def _on_enter_pressed(self, session: TerminalSession) -> bool:
        """Runs before Enter is sent. Records the command and may open vi/nano in the editor.

        Returns True when the Enter key was consumed (the command will not run remotely).
        """
        if session.alt_screen_active:  # inside a remote full-screen program
            session.typed_line, session.typed_line_dirty = "", False
            return False
        screen_line = self._cursor_line(session)
        secret = is_secret_prompt(screen_line)
        if secret or not session.typed_line_dirty:
            command = session.typed_line.strip() if not secret else ""
        else:
            command = extract_command(screen_line)
        session.typed_line, session.typed_line_dirty = "", False

        if not secret and command and self.settings.get("intercept_editors", False):
            parsed = parse_editor_command(command)
            if parsed and session.connection is not None and getattr(session.connection, "label", "") == "SSH":
                if session.recorder is not None:
                    session.recorder.record_note(f"opened in the built-in editor: {command}")
                self._open_files_from_terminal(session, command, *parsed)
                return True

        if session.recorder is not None:
            session.recorder.record_line(
                command, secret=secret, prompt=screen_line.strip()[-60:], where=extract_prompt(screen_line)
            )
        return False

    def _open_files_from_terminal(self, session: TerminalSession, command: str, sudo: bool, files: list[str]) -> None:
        """``vim file`` typed in an SSH terminal: edit the file(s) here over SFTP instead."""
        session.send("\x15")  # wipe the typed command from the remote shell's input line
        needs_cwd = any(not f.startswith(("/", "~")) for f in files)
        token = uuid.uuid4().hex[:10]
        if needs_cwd:
            # Ask the shell for its working directory; the leading space keeps it out of history.
            session.send(f" printf '__MMTE_CWD_{token}__%s__END\\n' \"$PWD\"\r")
        label = session.connected_label
        self.status_label.setText(f"Opening {', '.join(files)} in the built-in editor ...")

        def sftp_for_shell():
            # Hop 0 is the host the terminal's shell runs on (later hops are SFTP-browser jumps).
            return get_hops(session)[0]["sftp"]

        def worker():
            try:
                sftp = sftp_for_shell()
                home = sftp.normalize(".")
                cwd = home
                if needs_cwd:
                    found = self._wait_for_cwd(session, token, timeout=6.0)
                    if found is None:
                        raise TimeoutError("could not read the shell's working directory")
                    cwd = found
                paths = [self._resolve_remote_path(f, cwd, home) for f in files]
            except Exception as exc:
                message = str(exc) or exc.__class__.__name__
                self.after(0, lambda: self._editor_fallback(session, command, message))
                return

            def open_all():
                editor = self.text_editor()
                for path in paths:
                    editor.open_remote(
                        sftp_for_shell,
                        path,
                        label=label,
                        on_saved=lambda doc: self.status_label.setText(f"Saved {doc.remote_path} ({label})"),
                        on_error=lambda msg, p=path: self._editor_fallback(session, command, f"{p}: {msg}"),
                        create_if_missing=True,
                    )
                note = "  (opened with your SSH login; saving may need write permission)" if sudo else ""
                self.status_label.setText(f"Editing {', '.join(paths)} in the built-in editor{note}")

            self.after(0, open_all)

        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def _resolve_remote_path(path: str, cwd: str, home: str) -> str:
        if path == "~":
            return home
        if path.startswith("~/"):
            return posixpath.normpath(posixpath.join(home, path[2:]))
        if path.startswith("/"):
            return posixpath.normpath(path)
        return posixpath.normpath(posixpath.join(cwd, path))

    @staticmethod
    def _wait_for_cwd(session: TerminalSession, token: str, timeout: float) -> str | None:
        pattern = re.compile(rf"__MMTE_CWD_{token}__(/[^\r\n]*?)__END")
        deadline = time_monotonic() + timeout
        with session.recv_condition:
            while True:
                match = pattern.search(session.recv_buffer)
                if match:
                    return match.group(1)
                remaining = deadline - time_monotonic()
                if remaining <= 0:
                    return None
                session.recv_condition.wait(min(0.2, remaining))

    def _editor_fallback(self, session: TerminalSession, command: str, reason: str) -> None:
        self.status_label.setText(f"Built-in editor: {reason}")
        if session not in self.sessions or session.connection is None:
            return
        answer = QMessageBox.question(
            self,
            "Open in terminal instead?",
            f"The file could not be opened in the built-in editor:\n\n{reason}\n\n"
            f"Run '{command}' in the terminal instead?",
        )
        if answer == QMessageBox.StandardButton.Yes:
            session.send(command + "\r")

    # --- macro recording ----------------------------------------------------------------
    def open_macro_dialog(self) -> None:
        if not self.sessions:
            self.new_terminal()
        MacroRecordDialog(self).exec()

    def stop_current_macro(self) -> None:
        s = self.current_session()
        if s is not None and s.recorder is not None:
            self.stop_macro_recording(s)

    @staticmethod
    def _connect_hint(session: TerminalSession) -> str:
        conn = session.connection
        label = getattr(conn, "label", "")
        if label == "SSH":
            return f"connect_ssh({conn.host!r}, {conn.username!r}, input('SSH password for {conn.username}@{conn.host}'), port={conn.port})"
        if label == "Telnet":
            return f"connect_telnet({conn.host!r}, port={conn.port})"
        if label == "Serial":
            return f"connect_serial({conn.port!r}, {getattr(conn, 'baudrate', 115200)})"
        return ""

    def macro_format(self) -> str:
        """``"python"`` or ``"ttl"``: what recorded macros are saved as."""
        value = str(self.settings.get("macro_format", "python")).lower()
        return "ttl" if value == "ttl" else "python"

    def set_macro_format(self, key: str) -> None:
        key = "ttl" if key == "ttl" else "python"
        self.settings.set("macro_format", key)
        for name, action in getattr(self, "macro_format_actions", {}).items():
            action.setChecked(name == key)
        self.status_label.setText("Recorded macros are saved as " + ("Tera Term (.ttl)" if key == "ttl" else "Python (.py)"))

    @staticmethod
    def _connect_hint_ttl(session: TerminalSession) -> str:
        conn = session.connection
        label = getattr(conn, "label", "")
        if label == "SSH":
            return f"connect '{conn.host} /ssh /user={conn.username} /passwd=PASSWORD /port={conn.port}'"
        if label == "Telnet":
            return f"connect '{conn.host} /telnet /port={conn.port}'"
        if label == "Serial":
            return f"(serial {conn.port}: connect the terminal before replaying)"
        return ""

    def start_macro_recording(self, session: TerminalSession) -> None:
        if session not in self.sessions or session.recorder is not None:
            return
        session.recorder = MacroRecorder(
            session_name=session.name,
            connection_label=session.connected_label,
            connect_hint=self._connect_hint(session),
        )
        session.typed_line, session.typed_line_dirty = "", False
        self._update_tab_text(session)
        self.select_session(session)
        self.status_label.setText(f"Recording macro on {session.name}")

    def stop_macro_recording(
        self, session: TerminalSession, ask_to_save: bool = True, open_in_editor: bool = True
    ) -> str | None:
        """Stop recording, generate the macro (Python or Tera Term, see Utility > Macro Format) and
        save / open it. Returns the script."""
        recorder = session.recorder
        if recorder is None:
            return None
        session.recorder = None
        ttl = self.macro_format() == "ttl"
        if ttl:
            hint = self._connect_hint_ttl(session) if recorder.connect_hint else ""
            script, ext, language, filter_name = recorder.to_ttl(hint), "ttl", "teraterm", "Tera Term Macro (*.ttl)"
        else:
            script, ext, language, filter_name = recorder.to_python(), "py", "python", "Python Script (*.py)"
        if session in self.sessions:
            self._update_tab_text(session)
            if session is self.active_session:
                self._update_recording_ui(session)
                self.header_label.setText(self._status_text(session))

        macro_dir = CONFIG_DIR / "macros"
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", session.name).strip("_") or "terminal"
        default_path = macro_dir / f"macro_{safe}_{recorder.started_wall:%Y%m%d_%H%M%S}.{ext}"
        saved_path = None
        if ask_to_save:
            macro_dir.mkdir(parents=True, exist_ok=True)
            path, _ = QFileDialog.getSaveFileName(
                self, "Save Recorded Macro", str(default_path), f"{filter_name};;All Files (*.*)"
            )
            if path:
                try:
                    Path(path).write_text(script, encoding="utf-8")
                    saved_path = path
                    self.status_label.setText(f"Macro saved to {path}")
                except Exception as exc:
                    QMessageBox.critical(self, "Save failed", f"Could not save the macro:\n\n{exc}")
        if open_in_editor:
            editor = self.text_editor()
            if saved_path:
                editor.open_local(saved_path)
            else:
                editor.open_text(default_path.name, script, language=language, suggested_path=str(default_path))
        return script

    def _update_recording_ui(self, s: TerminalSession) -> None:
        recording = s.recorder is not None
        self.stop_macro_action.setEnabled(recording)
        if not recording:
            if self.rec_badge.isVisible():
                self.rec_badge.hide()
            return
        seconds = int(s.recorder.elapsed())
        dot = "\u25cf" if self._rec_blink_on else "\u25cb"
        self.rec_badge.setText(
            f"{dot}  REC  {seconds // 60}:{seconds % 60:02d}  \u00b7  {s.recorder.command_count} cmd"
        )
        if not self.rec_badge.isVisible():
            self.rec_badge.show()

    def _blink_recording(self) -> None:
        self._rec_blink_on = not self._rec_blink_on
        s = self.active_session
        if s is not None and s.recorder is not None:
            self._update_recording_ui(s)

    def closeEvent(self, event):
        for s in list(self.sessions):
            if s.recorder is not None:
                self.stop_macro_recording(s, ask_to_save=True, open_in_editor=False)
        if self._text_editor is not None and self._text_editor.isVisible() and not self._text_editor.close():
            event.ignore()  # the user cancelled closing an editor tab with unsaved changes
            return
        self.mcp_sharing.stop()
        for s in list(self.sessions):
            s.close()
        event.accept()