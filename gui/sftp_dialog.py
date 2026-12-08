from __future__ import annotations
import os
import stat
import threading
import time
import posixpath
from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QDialog, QLabel, QPushButton, QLineEdit, QComboBox, QTreeWidget, QStyle, QHeaderView,
    QTreeWidgetItem, QFrame, QVBoxLayout, QHBoxLayout, QGridLayout,
    QFileDialog, QMessageBox, QInputDialog
)

from core.sftp_paging import Task, human_size, DirectoryPages
from core.sftp_listing import describe, matches
from core.sftp_hops import (
    get_hops, add_jump_hop, get_active_sftp, remove_last_hop,
    upload_folder, download_folder,
)


class AddHopDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self._parent_ref = parent
        self.result = None
        self.setWindowTitle("Add Jump Hop")
        self.resize(380, 260)
        self.setModal(True)

        grid = QGridLayout(self)
        title = QLabel("Tunnel to Next Server")
        f = QFont(); f.setPointSize(13); f.setBold(True)
        title.setFont(f)
        grid.addWidget(title, 0, 0, 1, 2)

        self.host_entry = QLineEdit()
        self.port_entry = QLineEdit("22")
        self.username_entry = QLineEdit()
        self.password_entry = QLineEdit()
        self.password_entry.setEchoMode(QLineEdit.EchoMode.Password)

        rows = [("Host/IP", self.host_entry), ("Port", self.port_entry), ("Username", self.username_entry), ("Password", self.password_entry)]
        for idx, (label, widget) in enumerate(rows, start=1):
            grid.addWidget(QLabel(label), idx, 0)
            grid.addWidget(widget, idx, 1)

        btn_row = QHBoxLayout()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        connect_btn = QPushButton("Connect")
        connect_btn.clicked.connect(self._ok)
        connect_btn.setDefault(True)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(connect_btn)
        grid.addLayout(btn_row, 6, 0, 1, 2)

    def _ok(self):
        if not self.host_entry.text().strip():
            QMessageBox.critical(self, "Missing host", "Enter the host/IP for this hop.")
            return
        try:
            port = int(self.port_entry.text() or "22")
        except ValueError:
            QMessageBox.critical(self, "Invalid port", "Port must be numeric.")
            return
        self.result = {
            "host": self.host_entry.text().strip(),
            "port": port,
            "username": self.username_entry.text().strip(),
            "password": self.password_entry.text(),
        }
        self.accept()


class FileItem(QTreeWidgetItem):
    def __lt__(self, other):
        col = self.treeWidget().sortColumn()
        if col in (2, 3):
            a, b = (i.data(col, Qt.ItemDataRole.UserRole) for i in (self, other))
            return (a is not None, a) < (b is not None, b)
        return self.text(col).casefold() < other.text(col).casefold()


class DropListWidget(QTreeWidget):
    """File list that accepts local files/folders dragged in from the OS file manager."""

    paths_dropped = pyqtSignal(list)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.setUniformRowHeights(True)
        self.setVerticalScrollMode(QTreeWidget.ScrollMode.ScrollPerPixel)
        self.setDragDropMode(QTreeWidget.DragDropMode.DropOnly)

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
        if not event.mimeData().hasUrls():
            return super().dropEvent(event)
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.toLocalFile()]
        event.acceptProposedAction()
        if paths:
            self.paths_dropped.emit(paths)


class SFTPBrowserDialog(QDialog):
    def __init__(self, app, session):
        super().__init__(app)
        self.app = app
        self.session = session
        self.setAcceptDrops(True)
        self.setWindowTitle(f"Remote Files \u2014 {session.name}")
        self.resize(940, 560)
        self.setModal(False)

        self.current_path = "."
        self.selected_entry = None
        self._nav_token = 0
        self._listing_ready = False
        self._task = self._aux = None
        self._pages = DirectoryPages()
        self._page_error = False
        self._closed = False
        self._busy = False

        self._build_ui()
        self._init_hops_and_list()
        self.show()

    def _build_ui(self):
        root = QVBoxLayout(self)

        hop_bar = QHBoxLayout()
        self.hop_combo = QComboBox()
        self.hop_combo.addItem("Connecting...")
        self.hop_combo.currentTextChanged.connect(self._on_hop_selected)
        hop_bar.addWidget(self.hop_combo, 1)
        hop_bar.insertWidget(0, QLabel("Connection"))
        add_hop_btn = QPushButton("Add Jump Hop…")
        add_hop_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon))
        add_hop_btn.setToolTip("Connect to another server through the selected SSH hop")
        add_hop_btn.setObjectName("AccentBtn")
        add_hop_btn.clicked.connect(self._add_hop_dialog)
        hop_bar.addWidget(add_hop_btn)
        rm_hop_btn = QPushButton("Remove Last Hop")
        rm_hop_btn.setObjectName("DangerBtn")
        rm_hop_btn.clicked.connect(self._remove_hop)
        hop_bar.addWidget(rm_hop_btn)
        root.addLayout(hop_bar)

        top = QHBoxLayout()
        self.path_entry = QLineEdit()
        self.path_entry.returnPressed.connect(lambda: self._navigate_to(self.path_entry.text()))
        top.addWidget(self.path_entry, 1)
        go_btn = QPushButton("Go")
        go_btn.clicked.connect(lambda: self._navigate_to(self.path_entry.text()))
        top.addWidget(go_btn)
        up_btn = QPushButton("Up")
        up_btn.clicked.connect(self._go_up)
        top.addWidget(up_btn)
        refresh_btn = QPushButton("Refresh")
        refresh_btn.clicked.connect(self._refresh)
        top.addWidget(refresh_btn)
        root.addLayout(top)

        actions = QHBoxLayout()
        newfolder_btn = QPushButton("New Folder...")
        newfolder_btn.clicked.connect(self._create_folder)
        actions.addWidget(newfolder_btn)
        upload_btn = QPushButton("Upload File...")
        upload_btn.setObjectName("AccentBtn")
        upload_btn.clicked.connect(self._upload_dialog)
        actions.addWidget(upload_btn)
        download_btn = QPushButton("Download Selected")
        download_btn.setObjectName("AccentBtn")
        download_btn.clicked.connect(self._download_selected)
        actions.addWidget(download_btn)
        upload_folder_btn = QPushButton("Upload Folder...")
        upload_folder_btn.setObjectName("AccentBtn")
        upload_folder_btn.clicked.connect(self._upload_folder_dialog)
        actions.addWidget(upload_folder_btn)
        download_folder_btn = QPushButton("Download Folder")
        download_folder_btn.setObjectName("AccentBtn")
        download_folder_btn.clicked.connect(self._download_folder)
        actions.addWidget(download_folder_btn)
        edit_btn = QPushButton("Open in Editor")
        edit_btn.setToolTip("Edit the selected file in the built-in editor (or double-click it)")
        edit_btn.clicked.connect(self._open_in_editor)
        actions.addWidget(edit_btn)
        delete_btn = QPushButton("Delete Selected")
        delete_btn.setObjectName("DangerBtn")
        delete_btn.clicked.connect(self._delete_selected)
        actions.addWidget(delete_btn)
        actions.addStretch(1)
        root.addLayout(actions)

        filters = QHBoxLayout()
        self.name_filter = QLineEdit()
        self.name_filter.setPlaceholderText("Filter by name…")
        self.name_filter.setClearButtonEnabled(True)
        self.size_filter = QComboBox()
        for label, bounds in [("Any size", (None, None)), ("Under 1 KiB", (None, 1024)),
                              ("1 KiB to <1 MiB", (1024, 2**20)), ("1 MiB to <100 MiB", (2**20, 100*2**20)),
                              ("100 MiB or more", (100*2**20, None))]:
            self.size_filter.addItem(label, bounds)
        self.date_filter = QComboBox()
        for label, days in [("Any date", None), ("Last 24 hours", 1), ("Last 7 days", 7), ("Last 30 days", 30)]:
            self.date_filter.addItem(label, days)
        filters.addWidget(self.name_filter, 1)
        filters.addWidget(self.size_filter)
        filters.addWidget(self.date_filter)
        root.addLayout(filters)
        tools = QHBoxLayout()
        self.search_text = QLineEdit(); self.search_text.setPlaceholderText('Find file or folder under current path…'); tools.addWidget(self.search_text, 1)
        search = QPushButton('Search location'); search.clicked.connect(self._search); tools.addWidget(search)
        self.search_text.returnPressed.connect(self._search)
        usage = QPushButton('Disk usage…'); usage.setToolTip('Run Linux du -sh for the selected item only'); usage.clicked.connect(self._usage); tools.addWidget(usage)
        root.addLayout(tools)
        self.list_widget = DropListWidget()
        self.list_widget.setHeaderLabels(["Name", "Permissions", "File size", "Modified (local time)"])
        self.list_widget.setRootIsDecorated(False)
        header = self.list_widget.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in (1, 2, 3):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.list_widget.paths_dropped.connect(self._upload_paths)
        self.list_widget.itemSelectionChanged.connect(self._sync_selection)
        self.list_widget.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.list_widget.setSortingEnabled(True)
        self.list_widget.sortItems(0, Qt.SortOrder.AscendingOrder)
        root.addWidget(self.list_widget, 1)
        pager = QHBoxLayout(); pager.addStretch(1)
        self.prev_page = QPushButton('‹ Previous'); self.next_page = QPushButton('Next ›')
        self.page_label = QLabel('Page 1')
        self.prev_page.clicked.connect(lambda: self._turn_page(-1))
        self.next_page.clicked.connect(lambda: self._turn_page(1))
        for control in (self.prev_page, self.page_label, self.next_page): pager.addWidget(control)
        root.addLayout(pager); self._update_pager()
        self.name_filter.textChanged.connect(self._apply_filters)
        self.size_filter.currentIndexChanged.connect(self._apply_filters)
        self.date_filter.currentIndexChanged.connect(self._apply_filters)
        # Enter in a line edit must never implicitly click the first dialog button.
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
            button.setDefault(False)
        self.path_entry.setFocus()

        self.status_label = QLabel("")
        self.status_label.setObjectName("Hint")
        root.addWidget(self.status_label)

    def _set_status(self, text):
        try:
            self.status_label.setText(text)
        except Exception:
            pass

    def _refresh_hop_menu(self):
        hops = self.session.sftp_hops
        labels = [h["label"] for h in hops]
        self.hop_combo.blockSignals(True)
        self.hop_combo.clear()
        self.hop_combo.addItems(labels)
        if labels:
            self.hop_combo.setCurrentIndex(self.session.active_hop_index)
        self.hop_combo.blockSignals(False)

    def _init_hops_and_list(self):
        def worker():
            try:
                get_hops(self.session)
                self.app.after(0, self._refresh_hop_menu)
                sftp = get_active_sftp(self.session)
                home = sftp.normalize(".")
                self.current_path = home
                self.app.after(0, self._refresh)
            except Exception as exc:
                self.app.after(0, lambda e=exc: self._set_status(f"SFTP connect failed: {e}"))
        threading.Thread(target=worker, daemon=True).start()

    def _on_hop_selected(self, label):
        if not label:
            return
        self._cancel_jobs(); self.list_widget.clear()
        hops = self.session.sftp_hops
        for idx, h in enumerate(hops):
            if h["label"] == label:
                self.session.active_hop_index = idx
                break
        self._set_status(f"Switched to {label}")

        def worker():
            try:
                sftp = get_active_sftp(self.session)
                home = sftp.normalize(".")
                self.current_path = home
                self.app.after(0, self._refresh)
            except Exception as exc:
                self.app.after(0, lambda e=exc: self._set_status(f"Failed to switch hop: {e}"))
        threading.Thread(target=worker, daemon=True).start()

    def _add_hop_dialog(self):
        d = AddHopDialog(self)
        if d.exec() != QDialog.DialogCode.Accepted or not d.result:
            return
        self._set_status(f"Tunneling to {d.result['host']}...")

        def worker():
            try:
                add_jump_hop(self.session, d.result["host"], d.result["port"], d.result["username"], d.result["password"])
                self.app.after(0, self._refresh_hop_menu)
                sftp = get_active_sftp(self.session)
                home = sftp.normalize(".")
                self.current_path = home
                self.app.after(0, self._refresh)
            except Exception as exc:
                error_text = str(exc)
                self.app.after(0, lambda: self._set_status(f"Jump hop failed: {error_text}"))
                self.app.after(0, lambda: QMessageBox.critical(
                    self, "Jump Hop Connection Failed",
                    f"Could not connect to {d.result['host']}:{d.result['port']}.\n\n{error_text}",
                ))
        threading.Thread(target=worker, daemon=True).start()

    def _remove_hop(self):
        if len(self.session.sftp_hops) <= 1:
            self._set_status("Only one hop remains; nothing to remove.")
            return
        remove_last_hop(self.session)
        self._refresh_hop_menu()

        def worker():
            try:
                sftp = get_active_sftp(self.session)
                home = sftp.normalize(".")
                self.current_path = home
                self.app.after(0, self._refresh)
            except Exception as exc:
                self.app.after(0, lambda e=exc: self._set_status(f"Failed to reload after removing hop: {e}"))
        threading.Thread(target=worker, daemon=True).start()

    def _navigate_to(self, path):
        self.current_path = path.strip() or "."
        self._refresh()

    def _go_up(self):
        parent = posixpath.dirname(self.current_path.rstrip("/")) or "/"
        self.current_path = parent
        self._refresh()

    def _refresh(self):
        if self._closed: return
        self._cancel_jobs()
        self.list_widget.clear(); self.selected_entry = None; self._listing_ready = False
        self.path_entry.setText(self.current_path); self._set_status('Loading first 20…')
        try: transport = self._transport()
        except Exception as exc:
            self._set_status(str(exc)); return
        task = self._task = Task(); self._busy = True; self._update_pager()
        def receive(rows, done, note):
            if self._task is not task: return
            self._busy = False
            self._page_error = bool(note)
            if not note:
                self._pages.received(rows, done)
                self._listing_ready = True
                self._show_page()
            else:
                self._set_status(note)
            self._update_pager()
        self._launch(task, transport, self.current_path, None, False, receive)

    def _transport(self):
        hops = self.session.sftp_hops
        if not hops: raise ValueError('SFTP not ready')
        client = hops[self.session.active_hop_index]['client'] or self.session.connection.client
        return client.get_transport()

    def _launch(self, task, transport, path, query, usage, callback):
        def deliver(rows, done, note):
            self.app.after(0, lambda: callback(rows, done, note))
        threading.Thread(target=task.run, args=(transport, path, query, usage, deliver), daemon=True).start()

    def _cancel_jobs(self):
        for task in (self._task, self._aux):
            if task: task.cancel()
        self._task = self._aux = None; self._busy = False
        self._pages = DirectoryPages(); self._page_error = False; self._update_pager()
        if getattr(self, '_result_dialog', None): self._result_dialog.reject()

    def done(self, code):
        self._closed = True; self._cancel_jobs(); super().done(code)

    def _update_pager(self):
        p = self._pages
        self.page_label.setText(p.label if not self._busy else 'Loading…')
        self.prev_page.setEnabled(not self._busy and p.index > 0)
        self.next_page.setEnabled(not self._busy and bool(p.loaded) and
            (p.index + 1 < len(p.loaded) or not (p.complete or self._page_error)))

    def _show_page(self):
        self.list_widget.clear(); self.selected_entry = None
        self._append_rows(self._pages.rows); self.list_widget.scrollToTop()

    def _turn_page(self, delta):
        if self._busy: return
        p = self._pages
        if p.visit(p.index + delta):
            self._show_page(); self._update_pager()
        elif delta > 0 and self._task and not (p.complete or self._page_error):
            self._busy = True; self._update_pager(); self._task.more.set()

    def _search(self):
        query = self.search_text.text().strip()
        if not query:
            self.search_text.setFocus(); self._set_status('Enter a partial file or folder name to search.'); return
        self._results(self.current_path, query, False)

    def _usage(self):
        if not self.selected_entry:
            self._set_status('Select a file or directory to measure.'); return
        self._results(posixpath.join(self.current_path, self.selected_entry['name']), None, True)

    def _results(self, path, query, usage):
        try: transport = self._transport()
        except Exception as exc:
            self._set_status(str(exc)); return
        dlg = QDialog(self); dlg.resize(650, 400); dlg.setWindowTitle('Linux disk usage' if usage else 'Search location')
        layout = QVBoxLayout(dlg); status = QLabel('Measuring '+path if usage else 'Searching under '+path); status.setTextFormat(Qt.TextFormat.PlainText); layout.addWidget(status)
        tree = QTreeWidget(); tree.setHeaderLabels(['Allocated size and path' if usage else 'Matching path (double-click to open location)']); layout.addWidget(tree)
        row = QHBoxLayout(); layout.addLayout(row); more = QPushButton('Next 20 matches'); stop = QPushButton('Stop'); close = QPushButton('Close')
        for btn in (more,stop,close): btn.setAutoDefault(False); row.addWidget(btn)
        more.setVisible(not usage); more.setEnabled(False); close.clicked.connect(dlg.reject)
        task = self._aux = Task(); self._result_dialog = dlg
        def cancel():
            if self._aux is task:
                self._aux = None; task.cancel()
            stop.setEnabled(False); more.setEnabled(False)
        def halt():
            cancel(); status.setText('Stopped. Results already found are kept.')
        stop.clicked.connect(halt)
        def request():
            more.setEnabled(False); task.more.set(); status.setText('Searching…')
        more.clicked.connect(request)
        def open_found(item, col):
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if data:
                dlg.accept(); self._navigate_to(data)
        tree.itemDoubleClicked.connect(open_found)
        def receive(rows, done, note):
            if self._aux is not task: return
            for e, folder, full in rows:
                item = QTreeWidgetItem([full]); item.setData(0, Qt.ItemDataRole.UserRole, full if folder else posixpath.dirname(full)); tree.addTopLevelItem(item)
            if usage and note and not note.startswith('Error:'): tree.addTopLevelItem(QTreeWidgetItem([note]))
            status.setText(note if note else f'{tree.topLevelItemCount()} matches · '+('search complete' if done else 'more available to check'))
            stop.setEnabled(not done); more.setEnabled(not done and note is None)
        self._launch(task, transport, path, query, usage, receive)
        dlg.exec(); cancel(); self._result_dialog = None; dlg.deleteLater()

    def _append_rows(self, rows):
        self.list_widget.setSortingEnabled(False)
        for entry, is_dir, _ in rows:
            item = FileItem(describe(entry))
            if is_dir:
                item.setText(2, '—'); item.setToolTip(2, 'Select Disk usage to measure folder contents')
            elif entry.st_size is not None:
                item.setText(2, human_size(entry.st_size)); item.setToolTip(2, f'{entry.st_size:,} bytes')
            icon = QStyle.StandardPixmap.SP_DirIcon if is_dir else QStyle.StandardPixmap.SP_FileIcon
            item.setIcon(0, self.style().standardIcon(icon))
            item.setData(0, Qt.ItemDataRole.UserRole, {"name": entry.filename, "is_dir": is_dir})
            item.remote_entry = entry
            item.setData(2, Qt.ItemDataRole.UserRole, None if is_dir else entry.st_size)
            item.setData(3, Qt.ItemDataRole.UserRole, entry.st_mtime)
            self.list_widget.addTopLevelItem(item)
        self.list_widget.setSortingEnabled(True)
        self._apply_filters()

    def _apply_filters(self, *_):
        if not self._listing_ready:
            return
        total = self.list_widget.topLevelItemCount()
        visible = 0
        name, bounds, days = self.name_filter.text().strip(), self.size_filter.currentData(), self.date_filter.currentData()
        now = time.time()
        for i in range(total):
            item = self.list_widget.topLevelItem(i)
            show = matches(item.remote_entry, name, bounds, days, now) and not (any(b is not None for b in bounds) and item.data(0, Qt.ItemDataRole.UserRole)["is_dir"])
            if not show:
                item.setSelected(False)
            item.setHidden(not show)
            visible += int(show)
        self._sync_selection()
        self._set_status(f"{visible} of {total} entries on this page" if total else "This folder is empty")

    def _sync_selection(self):
        items = self.list_widget.selectedItems()
        self.selected_entry = items[0].data(0, Qt.ItemDataRole.UserRole) if items else None

    def _on_item_double_clicked(self, item, column):
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data:
            return
        if data["is_dir"]:
            self.current_path = posixpath.join(self.current_path.rstrip("/") or "/", data["name"])
            self._refresh()
        else:
            self.selected_entry = data
            self._open_in_editor()

    def _open_in_editor(self):
        """Edit the selected remote file in the app's built-in editor (saved back over SFTP)."""
        if not self.selected_entry or self.selected_entry["is_dir"]:
            QMessageBox.warning(self, "No file selected", "Select a remote file (not a folder) to edit.")
            return
        remote_path = posixpath.join(self.current_path.rstrip("/") or "/", self.selected_entry["name"])
        hops = self.session.sftp_hops
        if not hops:
            QMessageBox.warning(self, "Not connected", "The SFTP session is not ready yet.")
            return
        hop = hops[self.session.active_hop_index]
        label = hop.get("label", "SFTP").split(": ", 1)[-1]

        def on_saved(_doc, name=self.selected_entry["name"]):
            self._set_status(f"Saved {name}")
            self._refresh()

        self.app.text_editor().open_remote(lambda h=hop: h["sftp"], remote_path, label=label, on_saved=on_saved)
        self._set_status(f"Opening {remote_path} in the editor ...")

    def _create_folder(self):
        name, ok = QInputDialog.getText(self, "New Folder", "Folder name:")
        name = name.strip()
        if not ok or not name:
            return
        if "/" in name or name in (".", ".."):
            QMessageBox.warning(self, "Invalid name", "Folder name cannot contain '/' or be '.' / '..'.")
            return
        remote_path = posixpath.join(self.current_path.rstrip("/") or "/", name)

        def worker():
            try:
                sftp = get_active_sftp(self.session)
                sftp.mkdir(remote_path)
                self.app.after(0, lambda: self._set_status(f"Created folder {name}"))
                self.app.after(0, self._refresh)
            except Exception as exc:
                self.app.after(0, lambda e=exc: self._set_status(f"Create folder failed: {e}"))
        threading.Thread(target=worker, daemon=True).start()

    def _upload_dialog(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Select file(s) to upload")
        if paths:
            self._upload_paths(list(paths))

    def _upload_paths(self, local_paths):
        target_dir = self.current_path

        def worker():
            try:
                sftp = get_active_sftp(self.session)
            except Exception as exc:
                self.app.after(0, lambda e=exc: self._set_status(f"SFTP unavailable: {e}"))
                return
            for lp in local_paths:
                name = Path(lp).name
                remote_path = posixpath.join(target_dir.rstrip("/") or "/", name)
                try:
                    self.app.after(0, lambda n=name: self._set_status(f"Uploading {n}..."))
                    if os.path.isdir(lp):
                        upload_folder(sftp, lp, remote_path)
                    else:
                        sftp.put(lp, remote_path)
                except Exception as exc:
                    self.app.after(0, lambda n=name, e=exc: self._set_status(f"Failed to upload {n}: {e}"))
                    return
            self.app.after(0, lambda: self._set_status("Upload complete"))
            self.app.after(0, self._refresh)
        threading.Thread(target=worker, daemon=True).start()

    def _download_selected(self):
        if not self.selected_entry or self.selected_entry["is_dir"]:
            QMessageBox.warning(self, "No file selected", "Select a remote file (not a folder) to download.")
            return
        name = self.selected_entry["name"]
        local_path, _ = QFileDialog.getSaveFileName(self, "Save file as", name)
        if not local_path:
            return
        remote_path = posixpath.join(self.current_path.rstrip("/") or "/", name)

        def worker():
            try:
                self.app.after(0, lambda: self._set_status(f"Downloading {name}..."))
                sftp = get_active_sftp(self.session)
                sftp.get(remote_path, local_path)
                self.app.after(0, lambda: self._set_status(f"Downloaded {name} -> {local_path}"))
            except Exception as exc:
                self.app.after(0, lambda e=exc: self._set_status(f"Download failed: {e}"))
        threading.Thread(target=worker, daemon=True).start()

    def _upload_folder_dialog(self):
        local_dir = QFileDialog.getExistingDirectory(self, "Select folder to upload")
        if not local_dir:
            return
        target_dir = self.current_path
        folder_name = Path(local_dir).name
        remote_target = posixpath.join(target_dir.rstrip("/") or "/", folder_name)

        def worker():
            try:
                sftp = get_active_sftp(self.session)
            except Exception as exc:
                self.app.after(0, lambda e=exc: self._set_status(f"SFTP unavailable: {e}"))
                return
            try:
                self.app.after(0, lambda: self._set_status(f"Uploading folder {folder_name}..."))

                def progress(local_path):
                    self.app.after(0, lambda: self._set_status(f"Uploading {Path(local_path).name}..."))

                upload_folder(sftp, local_dir, remote_target, progress_cb=progress)
                self.app.after(0, lambda: self._set_status(f"Folder '{folder_name}' uploaded"))
                self.app.after(0, self._refresh)
            except Exception as exc:
                self.app.after(0, lambda e=exc: self._set_status(f"Folder upload failed: {e}"))
        threading.Thread(target=worker, daemon=True).start()

    def _download_folder(self):
        if not self.selected_entry or not self.selected_entry["is_dir"]:
            QMessageBox.warning(self, "No folder selected", "Select a remote folder (not a file) to download.")
            return
        name = self.selected_entry["name"]
        local_parent = QFileDialog.getExistingDirectory(self, "Choose where to save the folder")
        if not local_parent:
            return
        remote_path = posixpath.join(self.current_path.rstrip("/") or "/", name)
        local_path = os.path.join(local_parent, name)

        def worker():
            try:
                sftp = get_active_sftp(self.session)
            except Exception as exc:
                self.app.after(0, lambda e=exc: self._set_status(f"SFTP unavailable: {e}"))
                return
            try:
                self.app.after(0, lambda: self._set_status(f"Downloading folder {name}..."))

                def progress(remote_p):
                    self.app.after(0, lambda: self._set_status(f"Downloading {posixpath.basename(remote_p)}..."))

                download_folder(sftp, remote_path, local_path, progress_cb=progress)
                self.app.after(0, lambda: self._set_status(f"Folder downloaded to {local_path}"))
            except Exception as exc:
                self.app.after(0, lambda e=exc: self._set_status(f"Folder download failed: {e}"))
        threading.Thread(target=worker, daemon=True).start()

    def _delete_selected(self):
        if not self.selected_entry:
            return
        if self.selected_entry["is_dir"]:
            QMessageBox.warning(self, "Not supported", "Folder deletion is not supported here.")
            return
        name = self.selected_entry["name"]
        if QMessageBox.question(self, "Delete file", f"Delete remote file '{name}'?") != QMessageBox.StandardButton.Yes:
            return
        remote_path = posixpath.join(self.current_path.rstrip("/") or "/", name)

        def worker():
            try:
                sftp = get_active_sftp(self.session)
                sftp.remove(remote_path)
                self.app.after(0, lambda: self._set_status(f"Deleted {name}"))
                self.app.after(0, self._refresh)
            except Exception as exc:
                self.app.after(0, lambda e=exc: self._set_status(f"Delete failed: {e}"))
        threading.Thread(target=worker, daemon=True).start()
