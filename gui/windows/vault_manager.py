"""Vault Manager page for mounting unlocked vaults at drive letters."""
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from gui.services.mount_service import mount_supported, normalize_mountpoint
from gui.services.vault_registry import vault_path_key


class VaultManagerPage(QWidget):
    """Mount and unmount the in-memory sessions owned by the main window."""

    mount_requested = Signal(str, str)
    unmount_requested = Signal(str)
    browse_requested = Signal(str)

    def __init__(
        self, sessions=None, mounts=None, on_back=None, parent=None
    ):
        super().__init__(parent)
        self.setObjectName("vaultManagerPage")
        self.sessions = sessions if sessions is not None else {}
        self.mounts = mounts if mounts is not None else {}
        self.on_back = on_back
        self._busy_paths = set()
        self._refreshing = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(34, 30, 34, 30)
        layout.setSpacing(20)

        header = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(4)
        title = QLabel("Vault Manager")
        title.setObjectName("pageTitle")
        subtitle = QLabel("Mount unlocked vaults at a Windows drive letter")
        subtitle.setObjectName("pageSubtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        header.addLayout(titles, 1)
        self.back_button = QPushButton("Back to Dashboard")
        self.back_button.setObjectName("secondaryButton")
        self.back_button.clicked.connect(
            lambda _checked=False: self._go_back()
        )
        self.back_button.setVisible(callable(self.on_back))
        header.addWidget(self.back_button)
        layout.addLayout(header)

        self.form_card = QFrame()
        self.form_card.setObjectName("formCard")
        form = QVBoxLayout(self.form_card)
        form.setContentsMargins(24, 24, 24, 24)
        form.setSpacing(12)

        vault_label = QLabel("Unlocked vault")
        vault_label.setObjectName("formLabel")
        form.addWidget(vault_label)
        self.vault_combo = QComboBox()
        self.vault_combo.setObjectName("vaultCombo")
        self.vault_combo.currentIndexChanged.connect(self._choice_changed)
        form.addWidget(self.vault_combo)

        mountpoint_label = QLabel("Drive letter")
        mountpoint_label.setObjectName("formLabel")
        form.addWidget(mountpoint_label)
        self.mountpoint_input = QLineEdit()
        self.mountpoint_input.setObjectName("formInput")
        self.mountpoint_input.setPlaceholderText("V:")
        self.mountpoint_input.setMaxLength(4)
        self.mountpoint_input.setToolTip(
            "Enter a Windows drive letter, for example V:."
        )
        self.mountpoint_input.returnPressed.connect(self._request_mount)
        form.addWidget(self.mountpoint_input)

        self.mount_hint = QLabel()
        self.mount_hint.setObjectName("formHint")
        self.mount_hint.setWordWrap(True)
        form.addWidget(self.mount_hint)

        self.error_label = QLabel()
        self.error_label.setObjectName("errorLabel")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        form.addWidget(self.error_label)

        buttons = QHBoxLayout()
        buttons.setSpacing(12)
        buttons.addStretch()
        self.browse_button = QPushButton("Browse files")
        self.browse_button.setObjectName("secondaryButton")
        self.browse_button.clicked.connect(
            lambda _checked=False: self._request_browse()
        )
        buttons.addWidget(self.browse_button)
        self.unmount_button = QPushButton("Unmount")
        self.unmount_button.setObjectName("dangerButton")
        self.unmount_button.clicked.connect(
            lambda _checked=False: self._request_unmount()
        )
        buttons.addWidget(self.unmount_button)
        self.mount_button = QPushButton("Mount vault")
        self.mount_button.setObjectName("primaryButton")
        self.mount_button.clicked.connect(
            lambda _checked=False: self._request_mount()
        )
        buttons.addWidget(self.mount_button)
        form.addLayout(buttons)
        layout.addWidget(self.form_card)

        self.status_card = QFrame()
        self.status_card.setObjectName("emptyState")
        status_layout = QVBoxLayout(self.status_card)
        status_layout.setContentsMargins(28, 26, 28, 26)
        status_layout.setSpacing(8)
        status_title = QLabel("Mount status")
        status_title.setObjectName("emptyTitle")
        status_layout.addWidget(status_title)
        self.status_label = QLabel()
        self.status_label.setObjectName("emptyDescription")
        self.status_label.setWordWrap(True)
        status_layout.addWidget(self.status_label)
        layout.addWidget(self.status_card)
        layout.addStretch()

        self.refresh_vaults()

    def _go_back(self) -> None:
        if callable(self.on_back):
            self.on_back()

    def selected_path(self):
        return self.vault_combo.currentData()

    def select_vault(self, path) -> bool:
        """Select a vault by its normalized registry path."""
        key = vault_path_key(path)
        for index in range(self.vault_combo.count()):
            item_path = self.vault_combo.itemData(index)
            if item_path and vault_path_key(item_path) == key:
                self.vault_combo.setCurrentIndex(index)
                return True
        return False

    def refresh_vaults(self, sessions=None, mounts=None, busy_paths=()) -> None:
        """Refresh session choices while preserving the current selection."""
        if sessions is not None:
            self.sessions = sessions
        if mounts is not None:
            self.mounts = mounts
        self._busy_paths = {vault_path_key(path) for path in busy_paths}
        selected = self.selected_path()
        self._refreshing = True
        try:
            self.vault_combo.clear()
            keys = set(self.sessions) | set(self.mounts)
            rows = []
            for key in keys:
                session = self.sessions.get(key)
                mount = self.mounts.get(key)
                if session is not None and session.path is not None:
                    path = session.path
                elif mount is not None:
                    path = mount.path
                else:
                    path = Path(key)
                rows.append((str(path), key, path, session, mount))
            for _text, key, path, session, mount in sorted(
                rows, key=lambda row: row[0].casefold()
            ):
                if mount is not None:
                    suffix = f" — Mounted at {mount.mountpoint}"
                elif session is not None:
                    suffix = " — Unlocked"
                else:
                    suffix = ""
                self.vault_combo.addItem(
                    f"{path.name} — {path}{suffix}", str(path)
                )
            if selected:
                self.select_vault(selected)
        finally:
            self._refreshing = False
        self._update_controls()

    def _choice_changed(self, _index: int) -> None:
        if not self._refreshing:
            self.clear_error()
            self._update_controls()

    def _update_controls(self) -> None:
        path = self.selected_path()
        key = vault_path_key(path) if path else None
        session = self.sessions.get(key) if key else None
        mount = self.mounts.get(key) if key else None
        busy = key in self._busy_paths if key else False
        supported = mount_supported()
        has_session = session is not None and session.data_key is not None

        self.vault_combo.setEnabled(self.vault_combo.count() > 0)
        self.mountpoint_input.setEnabled(
            has_session and mount is None and not busy and supported
        )
        self.mount_button.setEnabled(
            has_session and mount is None and not busy and supported
        )
        self.unmount_button.setEnabled(mount is not None and not busy)
        self.browse_button.setEnabled(mount is not None and not busy)

        if mount is not None:
            self.mount_hint.setText(
                f"Mounted at {mount.mountpoint}. Unmount before locking."
            )
            self.status_label.setText(
                f"{mount.path}\nDrive: {mount.mountpoint}\n"
                "The vault remains unlocked while mounted."
            )
        elif busy:
            self.mount_hint.setText("Mount operation in progress...")
            self.status_label.setText("Please wait for the operation to finish.")
        elif not has_session:
            self.mount_hint.setText(
                "Unlock a vault before mounting it."
                if self.vault_combo.count() == 0
                else "Select an unlocked vault."
            )
            self.status_label.setText(
                "No unlocked vaults are available. Unlock a vault first."
            )
        elif not supported:
            self.mount_hint.setText("Mounting is only available on Windows.")
            self.status_label.setText(
                "Install and use WinFsp on Windows to create a drive-letter mount."
            )
        else:
            self.mount_hint.setText("Enter a drive letter, for example V:.")
            self.status_label.setText(
                f"{session.vault.path}\nThe vault is unlocked but not mounted."
            )

    def _request_mount(self) -> None:
        path = self.selected_path()
        if not path:
            self.show_error("Select an unlocked vault.")
            return
        try:
            mountpoint = normalize_mountpoint(self.mountpoint_input.text())
        except ValueError as exc:
            self.show_error(str(exc))
            return
        self.clear_error()
        self.mount_requested.emit(str(path), mountpoint)

    def _request_unmount(self) -> None:
        path = self.selected_path()
        if not path:
            self.show_error("Select a mounted vault.")
            return
        self.clear_error()
        self.unmount_requested.emit(str(path))

    def _request_browse(self) -> None:
        path = self.selected_path()
        if not path:
            self.show_error("Select a mounted vault.")
            return
        self.clear_error()
        self.browse_requested.emit(str(path))

    def show_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.show()

    def clear_error(self) -> None:
        self.error_label.clear()
        self.error_label.hide()
