"""Mounted vault file browser with safe, confirmed file management."""
from PySide6.QtCore import Signal, Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QMessageBox,
    QPushButton,
    QComboBox,
    QFileDialog,
    QVBoxLayout,
    QWidget,
)

from app.paths import UnsafePathError, validate_vault_name
from gui.services.file_preview import TextDocument, decode_text, encode_text
from gui.services.file_service import (
    MAX_FILE_OPERATION_BYTES,
    FileOperationRequest,
    join_vault_path,
    parent_vault_path,
)
from gui.services.vault_registry import vault_path_key


class FileBrowserPage(QWidget):
    """Browse and manage files only while their vault is mounted and unlocked."""

    operation_requested = Signal(object)
    external_open_requested = Signal(str, str, str)

    def __init__(self, sessions=None, mounts=None, on_back=None, parent=None):
        super().__init__(parent)
        self.setObjectName("fileBrowserPage")
        self.sessions = sessions if sessions is not None else {}
        self.mounts = mounts if mounts is not None else {}
        self.on_back = on_back
        self._refreshing = False
        self._operation_busy = False
        self._busy_paths = set()
        self._active_request = None
        self.current_path = ""
        self._loaded_vault_key = None
        self._loaded = False
        self._selected_relative_path = ""
        self._loaded_file_path = ""
        self._editor_mode = "text"
        self._file_encoding = "utf-8"
        self._file_bom = b""
        self._editor_dirty = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(34, 30, 34, 30)
        layout.setSpacing(14)

        header = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(4)
        title = QLabel("File Browser")
        title.setObjectName("pageTitle")
        subtitle = QLabel("Files in an unlocked, mounted vault")
        subtitle.setObjectName("pageSubtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        header.addLayout(titles, 1)
        self.back_button = QPushButton("Back to Dashboard")
        self.back_button.setObjectName("secondaryButton")
        self.back_button.clicked.connect(lambda _checked=False: self._go_back())
        header.addWidget(self.back_button)
        layout.addLayout(header)

        vault_label = QLabel("Mounted vault")
        vault_label.setObjectName("formLabel")
        layout.addWidget(vault_label)
        self.vault_combo = QComboBox()
        self.vault_combo.setObjectName("vaultCombo")
        self.vault_combo.currentIndexChanged.connect(self._choice_changed)
        layout.addWidget(self.vault_combo)
        self.mount_hint = QLabel()
        self.mount_hint.setObjectName("formHint")
        self.mount_hint.setWordWrap(True)
        layout.addWidget(self.mount_hint)

        path_row = QHBoxLayout()
        self.up_button = QPushButton("Up")
        self.up_button.setObjectName("secondaryButton")
        self.up_button.clicked.connect(lambda _checked=False: self._go_up())
        path_row.addWidget(self.up_button)
        self.path_label = QLabel("/")
        self.path_label.setObjectName("vaultPath")
        self.path_label.setWordWrap(True)
        path_row.addWidget(self.path_label, 1)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setObjectName("secondaryButton")
        self.refresh_button.clicked.connect(
            lambda _checked=False: self._refresh_directory()
        )
        path_row.addWidget(self.refresh_button)
        layout.addLayout(path_row)

        self.file_list = QListWidget()
        self.file_list.setObjectName("fileList")
        self.file_list.currentItemChanged.connect(self._selection_changed)
        self.file_list.itemDoubleClicked.connect(self._entry_double_clicked)
        layout.addWidget(self.file_list, 1)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.new_file_button = QPushButton("New file")
        self.new_file_button.setObjectName("secondaryButton")
        self.new_file_button.clicked.connect(
            lambda _checked=False: self._new_file()
        )
        toolbar.addWidget(self.new_file_button)
        self.new_folder_button = QPushButton("New folder")
        self.new_folder_button.setObjectName("secondaryButton")
        self.new_folder_button.clicked.connect(
            lambda _checked=False: self._new_folder()
        )
        toolbar.addWidget(self.new_folder_button)
        self.rename_button = QPushButton("Rename")
        self.rename_button.setObjectName("secondaryButton")
        self.rename_button.clicked.connect(
            lambda _checked=False: self._rename_selected()
        )
        toolbar.addWidget(self.rename_button)
        self.delete_button = QPushButton("Delete")
        self.delete_button.setObjectName("dangerButton")
        self.delete_button.clicked.connect(
            lambda _checked=False: self._delete_selected()
        )
        toolbar.addWidget(self.delete_button)
        toolbar.addStretch()
        layout.addLayout(toolbar)

        editor_options = QHBoxLayout()
        editor_options.setSpacing(8)
        self.editor_mode_label = QLabel("Select a file to preview or edit")
        self.editor_mode_label.setObjectName("formHint")
        self.editor_mode_label.setWordWrap(True)
        editor_options.addWidget(self.editor_mode_label, 1)
        self.editor_format = QComboBox()
        self.editor_format.setObjectName("editorFormat")
        self.editor_format.addItems(["Plain text", "Hex"])
        self.editor_format.setToolTip("Choose how the loaded file is displayed")
        self.editor_format.currentTextChanged.connect(
            self._editor_format_changed
        )
        editor_options.addWidget(self.editor_format)
        layout.addLayout(editor_options)

        self.editor = QPlainTextEdit()
        self.editor.setObjectName("fileEditor")
        self.editor.setPlaceholderText("File contents appear here")
        self.editor.textChanged.connect(self._editor_changed)
        layout.addWidget(self.editor, 1)

        file_actions = QHBoxLayout()
        file_actions.setSpacing(8)
        self.open_external_button = QPushButton("Open externally")
        self.open_external_button.setObjectName("secondaryButton")
        self.open_external_button.setToolTip(
            "Open with the default application. Close external applications "
            "before unmounting the vault."
        )
        self.open_external_button.clicked.connect(
            lambda _checked=False: self._request_external_open()
        )
        file_actions.addWidget(self.open_external_button)
        self.open_with_button = QPushButton("Open with…")
        self.open_with_button.setObjectName("secondaryButton")
        self.open_with_button.setToolTip(
            "Choose an installed executable to open this mounted file."
        )
        self.open_with_button.clicked.connect(
            lambda _checked=False: self._choose_external_application()
        )
        file_actions.addWidget(self.open_with_button)
        file_actions.addStretch()
        self.save_button = QPushButton("Save file")
        self.save_button.setObjectName("primaryButton")
        self.save_button.clicked.connect(lambda _checked=False: self._save_file())
        file_actions.addWidget(self.save_button)
        layout.addLayout(file_actions)

        self.status_label = QLabel()
        self.status_label.setObjectName("formHint")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        self.error_label = QLabel()
        self.error_label.setObjectName("errorLabel")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        layout.addWidget(self.error_label)

        self.refresh_vaults()

    def _go_back(self) -> None:
        if callable(self.on_back):
            self.on_back()

    def _request_external_open(self, program: str = "") -> None:
        """Ask MainWindow to open a validated path in an OS application."""
        if self._operation_busy:
            return
        if self._editor_dirty:
            self.show_error(
                "Save your changes before opening the file externally."
            )
            return
        entry = self._selected_entry()
        vault_path = self.selected_path()
        if entry is None or entry.is_directory or not vault_path:
            self.show_error("Select a file to open externally.")
            return
        self.external_open_requested.emit(str(vault_path), entry.path, program)

    def _choose_external_application(self) -> None:
        program, _selected_filter = QFileDialog.getOpenFileName(
            self,
            "Choose an application",
            "",
            "Executable files (*.exe *.app *.bin);;All files (*)",
        )
        if program:
            self._request_external_open(program)

    def selected_path(self):
        return self.vault_combo.currentData()

    def select_vault(self, path, notify: bool = True) -> bool:
        key = vault_path_key(path)
        for index in range(self.vault_combo.count()):
            item_path = self.vault_combo.itemData(index)
            if item_path and vault_path_key(item_path) == key:
                self._refreshing = True
                try:
                    self.vault_combo.setCurrentIndex(index)
                finally:
                    self._refreshing = False
                if notify:
                    self._choice_changed(index)
                return True
        return False

    def refresh_vaults(self, sessions=None, mounts=None, busy_paths=()) -> None:
        if sessions is not None:
            self.sessions = sessions
        if mounts is not None:
            self.mounts = mounts
        self._busy_paths = {vault_path_key(path) for path in busy_paths}
        selected = self.selected_path()
        previous_key = vault_path_key(selected) if selected else None
        self._refreshing = True
        try:
            self.vault_combo.clear()
            rows = []
            for key, mount in self.mounts.items():
                session = self.sessions.get(key)
                path = (
                    session.path
                    if session is not None and session.path is not None
                    else mount.path
                )
                rows.append((str(path), key, path, mount, session))
            for _text, key, path, mount, session in sorted(
                rows, key=lambda row: row[0].casefold()
            ):
                suffix = f" — {mount.mountpoint}"
                if session is None or session.data_key is None:
                    suffix += " — Locked"
                self.vault_combo.addItem(
                    f"{path.name}{suffix} — {path}", str(path)
                )
            if selected:
                self.select_vault(selected, notify=False)
        finally:
            self._refreshing = False

        current = self.selected_path()
        current_key = vault_path_key(current) if current else None
        if previous_key != current_key or current_key not in self.mounts:
            self.current_path = ""
            self._loaded = False
            self._loaded_vault_key = None
            self._clear_browser()
        self._update_controls()

    def _choice_changed(self, _index: int) -> None:
        if self._refreshing:
            return
        self.current_path = ""
        self._loaded = False
        self._loaded_vault_key = None
        self._clear_browser()
        self.open_selected_vault(force=True)

    def open_selected_vault(self, force: bool = False) -> bool:
        if self._operation_busy:
            return False
        path = self.selected_path()
        if not path:
            self._clear_browser()
            self._update_controls()
            return False
        key = vault_path_key(path)
        mount = self.mounts.get(key)
        session = self.sessions.get(key)
        if (
            mount is None
            or session is None
            or session.vault is None
            or session.data_key is None
        ):
            self._clear_browser()
            self._update_controls()
            return False
        if not force and self._loaded and self._loaded_vault_key == key:
            return True
        self.current_path = ""
        self._clear_file_view()
        return self._request_operation("list", path="")

    def _request_operation(
        self,
        operation: str,
        path: str = "",
        new_path: str = "",
        content=None,
        recursive: bool = False,
    ) -> bool:
        if self._operation_busy:
            return False
        vault_path = self.selected_path()
        if not vault_path:
            self.show_error("Select a mounted vault.")
            return False
        if operation == "list":
            self.current_path = path
            self.path_label.setText(path or "/")
        request = FileOperationRequest(
            vault_path=str(vault_path),
            operation=operation,
            path=path,
            new_path=new_path,
            content=content if content is not None else bytearray(),
            recursive=recursive,
        )
        self._active_request = request
        self._operation_busy = True
        self.error_label.hide()
        self.status_label.setText("Working...")
        self._update_controls()
        self.operation_requested.emit(request)
        return True

    def complete_operation(self, request, result, error=None) -> None:
        if self._active_request is not request:
            return
        self._active_request = None
        self._operation_busy = False
        if error:
            self.show_error(error)
            self.status_label.setText("File operation failed.")
            self._update_controls()
            return
        self.error_label.hide()

        if request.operation == "list":
            if self._matches_list_request(request):
                self.current_path = request.path
                self.path_label.setText(request.path or "/")
                entries = list(result or [])
                self._set_entries(entries)
                self._loaded_vault_key = vault_path_key(request.vault_path)
                self._loaded = True
                self.status_label.setText(f"{len(entries)} item(s).")
        elif request.operation == "read":
            if self._matches_file_request(request):
                self._loaded_file_path = request.path
                self._show_file_data(result or bytearray())
                self.status_label.setText("File loaded.")
        elif request.operation in {
            "create_file",
            "create_directory",
            "rename",
            "delete",
        }:
            self.status_label.setText("Change saved.")
            self._selected_relative_path = ""
            self._clear_editor()
            if self._matches_vault_request(request):
                self._request_operation("list", path=self.current_path)
        elif request.operation == "write_file":
            if self._matches_file_request(request):
                self._editor_dirty = False
            self.status_label.setText("File saved.")
        self._update_controls()

    def _matches_vault_request(self, request) -> bool:
        path = self.selected_path()
        return bool(path) and vault_path_key(path) == vault_path_key(
            request.vault_path
        )

    def _matches_list_request(self, request) -> bool:
        return (
            self._matches_vault_request(request)
            and self.current_path == request.path
        )

    def _matches_file_request(self, request) -> bool:
        return (
            self._matches_vault_request(request)
            and self._selected_relative_path == request.path
        )

    def _set_entries(self, entries) -> None:
        self._refreshing = True
        try:
            self.file_list.clear()
            for entry in entries:
                kind = "Folder" if entry.is_directory else "File"
                item = QListWidgetItem(f"[{kind}] {entry.name}")
                item.setData(Qt.ItemDataRole.UserRole, entry)
                detail = entry.path
                if entry.size is not None and not entry.is_directory:
                    detail += f" · {entry.size} bytes"
                item.setToolTip(detail)
                self.file_list.addItem(item)
        finally:
            self._refreshing = False
        self._selected_relative_path = ""
        self._clear_editor()

    def _selection_changed(self, _current=None, _previous=None) -> None:
        if self._refreshing:
            return
        item = self.file_list.currentItem()
        entry = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if entry is None or entry.is_directory:
            self._selected_relative_path = ""
            self._clear_editor()
            self._update_controls()
            return
        if entry.path != self._selected_relative_path:
            self._loaded_file_path = ""
            self._clear_editor()
        self._selected_relative_path = entry.path
        if not self._operation_busy:
            self._request_operation("read", path=entry.path)

    def _entry_double_clicked(self, item) -> None:
        if self._operation_busy or item is None:
            return
        entry = item.data(Qt.ItemDataRole.UserRole)
        if entry is not None and entry.is_directory:
            self.current_path = entry.path
            self._selected_relative_path = ""
            self._clear_editor()
            self._request_operation("list", path=entry.path)

    def _go_up(self) -> None:
        if self._operation_busy or not self.current_path:
            return
        self.current_path = parent_vault_path(self.current_path)
        self._request_operation("list", path=self.current_path)

    def _refresh_directory(self) -> None:
        if not self._operation_busy:
            self._request_operation("list", path=self.current_path)

    def _prompt_name(self, title: str, label: str):
        name, accepted = QInputDialog.getText(self, title, label)
        if not accepted:
            return None
        name = name.strip()
        if not name:
            self.show_error("Enter a name.")
            return None
        return name

    def _validated_request_path(self, name: str):
        path = join_vault_path(self.current_path, name)
        try:
            return validate_vault_name(path)
        except (UnsafePathError, TypeError, ValueError) as exc:
            self.show_error(str(exc))
            return None

    def _new_file(self) -> None:
        name = self._prompt_name("New file", "File name:")
        if name is None:
            return
        path = self._validated_request_path(name)
        if path is not None:
            self._request_operation("create_file", path=path)

    def _new_folder(self) -> None:
        name = self._prompt_name("New folder", "Folder name:")
        if name is None:
            return
        path = self._validated_request_path(name)
        if path is not None:
            self._request_operation("create_directory", path=path)

    def _selected_entry(self):
        item = self.file_list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _rename_selected(self) -> None:
        entry = self._selected_entry()
        if entry is None:
            self.show_error("Select a file or folder to rename.")
            return
        name = self._prompt_name("Rename", "New name:")
        if name is None:
            return
        # Rename within the entry's current folder; the prompt is a name, not
        # a move operation.
        new_path = join_vault_path(parent_vault_path(entry.path), name)
        try:
            new_path = validate_vault_name(new_path)
        except (UnsafePathError, TypeError, ValueError) as exc:
            self.show_error(str(exc))
            return
        self._request_operation("rename", path=entry.path, new_path=new_path)

    def _delete_selected(self) -> None:
        entry = self._selected_entry()
        if entry is None:
            self.show_error("Select a file or folder to delete.")
            return
        message = f"Delete {entry.path}?"
        if entry.is_directory:
            message += "\nAll contents of this folder will be deleted."
        answer = QMessageBox.question(
            self,
            "Confirm delete",
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._request_operation(
                "delete", path=entry.path, recursive=entry.is_directory
            )

    def _display_editor(
        self, mode: str, content: str, label: str, dirty: bool = False
    ) -> None:
        previous = self._refreshing
        self._refreshing = True
        try:
            self._editor_mode = mode
            self.editor_format.setCurrentText(
                "Plain text" if mode == "text" else "Hex"
            )
            self.editor.setPlainText(content)
            self.editor_mode_label.setText(label)
            self._editor_dirty = dirty
        finally:
            self._refreshing = previous

    def _reset_editor_format(self) -> None:
        previous = self._refreshing
        self._refreshing = True
        try:
            self.editor_format.setCurrentText(
                "Plain text" if self._editor_mode == "text" else "Hex"
            )
        finally:
            self._refreshing = previous

    def _editor_format_changed(self, text: str) -> None:
        if self._refreshing:
            return
        self._change_editor_mode("text" if text == "Plain text" else "hex")

    def _change_editor_mode(self, mode: str) -> None:
        if mode == self._editor_mode:
            return
        if not self._loaded_file_path or self._operation_busy:
            self._reset_editor_format()
            return

        current = self.editor.toPlainText()
        try:
            if mode == "hex":
                if self._editor_mode == "text":
                    raw = encode_text(
                        TextDocument(
                            current, self._file_encoding, self._file_bom
                        )
                    )
                else:
                    raw = bytes.fromhex("".join(current.split()))
                content = raw.hex(" ")
                label = (
                    "Hex editor. Edit hex and save to replace the file."
                )
            else:
                if self._editor_mode != "hex":
                    return
                raw = bytes.fromhex("".join(current.split()))
                document = decode_text(
                    raw,
                    self._selected_entry().name
                    if self._selected_entry() is not None
                    else "",
                    self._file_encoding,
                )
                if document is None:
                    raise ValueError(
                        "This file is not valid plain text in its current encoding. "
                        "Use Hex or open it externally."
                    )
                self._file_encoding = document.encoding
                self._file_bom = document.bom
                content = document.text
                label = f"Plain text ({document.encoding}). Edit and save as text."
        except (ValueError, UnicodeError, LookupError) as exc:
            self.show_error(
                str(exc)
                or "The file cannot be displayed in the requested format."
            )
            self._reset_editor_format()
            return

        self._display_editor(mode, content, label, self._editor_dirty)
        self._update_controls()

    def _save_file(self) -> None:
        if (
            not self._selected_relative_path
            or self._loaded_file_path != self._selected_relative_path
            or self._operation_busy
        ):
            return
        text = self.editor.toPlainText()
        try:
            if self._editor_mode == "hex":
                raw = bytes.fromhex("".join(text.split()))
            else:
                raw = encode_text(
                    TextDocument(text, self._file_encoding, self._file_bom)
                )
        except (ValueError, UnicodeError, LookupError):
            if self._editor_mode == "hex":
                message = "Enter valid hexadecimal data for this binary file."
            else:
                message = (
                    "This text cannot be represented in the file's current "
                    "encoding. Reopen the file or choose Hex before saving."
                )
            self.show_error(message)
            return
        if len(raw) > MAX_FILE_OPERATION_BYTES:
            self.show_error("Files larger than 64 MiB cannot be saved.")
            return
        self._request_operation(
            "write_file",
            path=self._selected_relative_path,
            content=bytearray(raw),
        )

    def _show_file_data(self, data) -> None:
        raw = bytes(data)
        entry = self._selected_entry()
        document = decode_text(raw, entry.name if entry is not None else "")
        self._file_encoding = document.encoding if document else "utf-8"
        self._file_bom = document.bom if document else b""
        if document is not None:
            self._display_editor(
                "text",
                document.text,
                f"Plain text ({document.encoding}). Edit and save as text.",
            )
        else:
            self._display_editor(
                "hex",
                raw.hex(" "),
                "Hex editor (binary file). Edit hex and save to replace it.",
            )

    def _clear_editor(self) -> None:
        self._loaded_file_path = ""
        self._file_encoding = "utf-8"
        self._file_bom = b""
        self._display_editor(
            "text", "", "Select a file to preview or edit"
        )

    def _editor_changed(self) -> None:
        if not self._refreshing:
            self._editor_dirty = True
            self._update_controls()

    def _clear_file_view(self) -> None:
        self._selected_relative_path = ""
        previous = self._refreshing
        self._refreshing = True
        try:
            self.file_list.clear()
        finally:
            self._refreshing = previous
        self._clear_editor()
        self.path_label.setText(self.current_path or "/")

    def _clear_browser(self) -> None:
        self.current_path = ""
        self._loaded = False
        self._loaded_vault_key = None
        self._clear_file_view()
        self.path_label.setText("/")

    def _update_controls(self) -> None:
        path = self.selected_path()
        key = vault_path_key(path) if path else None
        mount = self.mounts.get(key) if key else None
        session = self.sessions.get(key) if key else None
        unlocked = (
            session is not None
            and session.vault is not None
            and session.data_key is not None
        )
        available = mount is not None and unlocked
        busy = self._operation_busy or (key in self._busy_paths if key else False)
        entry = self._selected_entry()
        has_entry_file = entry is not None and not entry.is_directory
        has_file = (
            has_entry_file
            and self._loaded_file_path == self._selected_relative_path
            and bool(self._selected_relative_path)
        )

        self.vault_combo.setEnabled(self.vault_combo.count() > 0 and not busy)
        self.up_button.setEnabled(available and bool(self.current_path) and not busy)
        self.refresh_button.setEnabled(available and not busy)
        self.file_list.setEnabled(available and not busy)
        for button in (
            self.new_file_button,
            self.new_folder_button,
        ):
            button.setEnabled(available and not busy)
        self.rename_button.setEnabled(available and entry is not None and not busy)
        self.delete_button.setEnabled(available and entry is not None and not busy)
        self.editor.setEnabled(has_file and available and not busy)
        self.editor_format.setEnabled(has_file and available and not busy)
        self.save_button.setEnabled(has_file and available and not busy)
        self.open_external_button.setEnabled(
            has_entry_file and available and not busy
        )
        self.open_with_button.setEnabled(
            has_entry_file and available and not busy
        )

        if mount is None:
            self.mount_hint.setText(
                "Mount a vault in Vault Manager to browse its files."
            )
        elif not unlocked:
            self.mount_hint.setText("Unlock this vault before browsing files.")
        elif busy:
            self.mount_hint.setText("File operation in progress. Please wait.")
        else:
            self.mount_hint.setText(
                f"Mounted at {mount.mountpoint}. Changes are written through WinFsp."
            )

    def show_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.show()

    def clear_error(self) -> None:
        self.error_label.clear()
        self.error_label.hide()
