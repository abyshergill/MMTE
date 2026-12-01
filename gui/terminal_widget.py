from __future__ import annotations
from gui.bracket_keys import bracket_control
from gui.helpers import mono_font
from PyQt6.QtCore import Qt, QEvent, QTimer
from PyQt6.QtGui import QColor, QPainter, QTextCharFormat, QTextCursor, QTextOption
from PyQt6.QtWidgets import QPlainTextEdit, QTextEdit
from core.theme import terminal_colors


class TerminalWidget(QPlainTextEdit):
    """
    Read-only viewport driven entirely by TerminalSession.render(). All key,
    mouse, resize, context-menu and drag/drop events are forwarded to the
    owning TerminalApp (self.app) with the associated TerminalSession
    (self.session), mirroring the per-session <bind> callbacks used in the
    original tkinter implementation.
    """

    def __init__(self, app: object):
        super().__init__()
        self.app = app
        self.session = None
        self._cursor_pos = None
        self._cursor_on = True
        self._cursor_timer = QTimer(self)
        self._cursor_timer.setInterval(500)
        self._cursor_timer.timeout.connect(self._blink_cursor)
        self.setObjectName("TerminalView")  # exempts it from generic text-input styling


        self.setReadOnly(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )

        self.setTabChangesFocus(False)
        self.setUndoRedoEnabled(False)

        self.setWordWrapMode(QTextOption.WrapMode.NoWrap)
 
        document = self.document()
        document.setDocumentMargin(0)
        text_option = document.defaultTextOption()
        text_option.setWrapMode(QTextOption.WrapMode.NoWrap)
        document.setDefaultTextOption(text_option)

        # Each terminal row is exactly `cols` characters and the remote side decides where long
        # lines continue. The widget must never wrap a row visually: that pushed the following
        # rows down so text appeared on top of other lines.
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.setAcceptDrops(True)
        self.setCursorWidth(0)

        self.setMaximumBlockCount(0)

        self.setViewportMargins(0, 0, 0, 0)

        self.setCenterOnScroll(False)

        self.setFont(mono_font(14))
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.DefaultContextMenu)

    

    def setPlainText(self, text: str) -> None:
        super().setPlainText(text)
        self._invalidate_layout()

    def insertPlainText(self, text: str) -> None:
        super().insertPlainText(text)
        self._invalidate_layout()

    def appendPlainText(self, text: str) -> None:
        super().appendPlainText(text)
        self._invalidate_layout()

    def _invalidate_layout(self) -> None:
        """Request one repaint without forcing a full document relayout."""
        self.viewport().update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._cursor_pos is None or not self._cursor_on:
            return
        cell = self._character_cursor()
        if cell is None:
            return
        settings = getattr(self.app, "settings", {})
        line = settings.get("cursor_shape", "block") == "line"
        pale = QColor(terminal_colors(settings)[1]).lightness() > 160
        if not (line or pale):
            return  # QTextEdit.ExtraSelection draws the white block and contrasting glyph.
        pos = QTextCursor(cell)
        pos.setPosition(cell.selectionStart())
        rect = self.cursorRect(pos)
        rect.setWidth(3 if line else max(1, self.cursorRect(cell).x() - rect.x()))
        painter = QPainter(self.viewport())
        if line:
            painter.fillRect(rect, QColor("#ffffff"))
        if pale:
            painter.setPen(QColor("#404854"))
            painter.drawRect(rect.adjusted(0, 0, -1, -1))
        painter.end()

    def replace_rendered_text(self, text: str) -> None:
        """Replace the complete terminal frame in one repaint."""
        self.setUpdatesEnabled(False)
        try:
           QPlainTextEdit.setPlainText(self, text)
        finally:
           self.setUpdatesEnabled(True)
        self.viewport().update()
    
    def set_terminal_cursor(self, row: int, column: int, visible: bool = True) -> None:
        self._cursor_pos = (row, column) if visible else None
        self._sync_cursor()

    def _character_cursor(self):
        row, column = self._cursor_pos
        block = self.document().findBlockByNumber(row)
        if not block.isValid():
            return None
        cursor = QTextCursor(self.document())
        cursor.setPosition(block.position() + min(max(0, column), block.length() - 1))
        cursor.movePosition(QTextCursor.MoveOperation.NextCharacter, QTextCursor.MoveMode.KeepAnchor)
        return cursor

    def _sync_cursor(self):
        if self._cursor_pos is None or not self.isVisible():
            self._cursor_timer.stop()
            self._cursor_on = False
        elif not self._cursor_timer.isActive():
            self._cursor_on = True
            self._cursor_timer.start()
        self._draw_cursor_phase()

    def _blink_cursor(self):
        self._cursor_on = not self._cursor_on
        self._draw_cursor_phase()

    def _draw_cursor_phase(self):
        marks = []
        if self._cursor_on and self._cursor_pos is not None and getattr(self.app, "settings", {}).get("cursor_shape", "block") != "line":
            cursor = self._character_cursor()
            if cursor is not None:
                selection = QTextEdit.ExtraSelection()
                selection.cursor = cursor
                selection.format = QTextCharFormat()
                selection.format.setBackground(QColor("#ffffff"))
                selection.format.setForeground(QColor("#111111"))
                marks.append(selection)
        self.setExtraSelections(marks)
        self.viewport().update()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_cursor()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._cursor_timer.stop()
        self._cursor_on = False
        self._draw_cursor_phase()

    def focusNextPrevChild(self, next_: bool) -> bool:
        """Prevent Qt from switching widget focus on Tab / Shift+Tab."""
        return False

    def event(self, event: QEvent) -> bool:
        """Catch Tab key at Qt's entry event pipeline before focus-navigation takes over."""
        if (event.type() == QEvent.Type.ShortcutOverride and self.session is not None
                and getattr(self.session, "connection", None) and (bracket_control(event) is not None or (
                    event.modifiers() == Qt.KeyboardModifier.ControlModifier
                    and Qt.Key.Key_A <= event.key() <= Qt.Key.Key_Z))):
            event.accept()  # Ctrl+O/X/B etc. belong to the remote editor.
            return True
        if event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                self.keyPressEvent(event)
                return True
        return super().event(event)

    def canInsertFromMimeData(self, source) -> bool:
        return False

    def insertFromMimeData(self, source) -> None:
        return

    # --- event forwarding -------------------------------------------------
    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        if self.session is not None and event.button() == Qt.MouseButton.LeftButton:
            self.app.handle_terminal_click(self.session, event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if self.session is not None and event.button() == Qt.MouseButton.LeftButton:
            self.app.handle_terminal_click(self.session, event)

    def keyPressEvent(self, event):
        if self.session is not None:
            self.app.handle_terminal_key(self.session, event)
            event.accept()
            return
        super().keyPressEvent(event)

    def wheelEvent(self, event):
        if self.session is not None:
            self.app.handle_mousewheel(self.session, event)
            event.accept()
            return
        super().wheelEvent(event)

    def contextMenuEvent(self, event):
        if self.session is not None:
            self.app.show_context_menu(self.session, event)
            return
        super().contextMenuEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._invalidate_layout()
        if self.session is not None:
            self.app.on_terminal_resize(self.session)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if self.session is None:
            super().dropEvent(event)
            return
        mime = event.mimeData()
        if mime.hasUrls():
            self.app.handle_file_drop(self.session, event)
            event.acceptProposedAction()
        elif mime.hasText():
            self.app.handle_text_drop(self.session, mime.text())
            event.acceptProposedAction()
        else:
            event.ignore()
