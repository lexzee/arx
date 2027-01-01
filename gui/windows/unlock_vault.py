"""Authenticate a registered vault and manage its in-memory unlocked session."""
from pathlib import Path

from PySide6.QtCore import Signal, Qt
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

from gui.services.vault_registry import VaultRegistry, vault_path_key
from gui.workers.authenticate_worker import AuthenticateVaultWorker


class UnlockVaultPage(QWidget):
    """Authenticate a vault without mounting it or persisting its data key."""

    unlocked = Signal(object)
    lock_requested = Signal(str)
    mount_requested = Signal(str)
    authentication_failed = Signal()
    authentication_settled = Signal()

    def __init__(
        self, registry=None, on_back=None, sessions=None, parent=None
    ):
        super().__init__(parent)
        self.setObjectName("unlockVaultPage")
        self.registry = registry if registry is not None else VaultRegistry()
        self.on_back = on_back
        # The main window and this page share the same in-memory session map.
        # Displaying one vault must not discard sessions belonging to others.
        self.sessions = sessions if sessions is not None else {}
        self._worker = None
        self.unlocked_session = None
        self._unlocked_path = None
        self._unlocked_paths = set()
        self._choice_keys = set()
        self._refreshing_choices = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(34, 30, 34, 30)
        layout.setSpacing(20)

        header = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(4)
        title = QLabel("Unlock Vault")
        title.setObjectName("pageTitle")
        subtitle = QLabel("Authenticate a registered vault")
        subtitle.setObjectName("pageSubtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        header.addLayout(titles, 1)
        self.back_button = QPushButton("Back to Dashboard")
        self.back_button.setObjectName("secondaryButton")
        self.back_button.clicked.connect(lambda _checked=False: self._go_back())
        header.addWidget(self.back_button)
        layout.addLayout(header)

        self.form_card = QFrame()
        self.form_card.setObjectName("formCard")
        form = QVBoxLayout(self.form_card)
        form.setContentsMargins(24, 24, 24, 24)
        form.setSpacing(12)

        vault_label = QLabel("Vault")
        vault_label.setObjectName("formLabel")
        form.addWidget(vault_label)
        self.vault_combo = QComboBox()
        self.vault_combo.setObjectName("vaultCombo")
        self.vault_combo.currentIndexChanged.connect(self._vault_choice_changed)
        form.addWidget(self.vault_combo)
        self.vault_hint = QLabel()
        self.vault_hint.setObjectName("formHint")
        self.vault_hint.setWordWrap(True)
        form.addWidget(self.vault_hint)

        password_label = QLabel("Password")
        password_label.setObjectName("formLabel")
        form.addWidget(password_label)
        self.password_input = QLineEdit()
        self.password_input.setObjectName("formInput")
        self.password_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_input.setPlaceholderText("Enter vault password")
        self.password_input.returnPressed.connect(self._start_unlock)
        form.addWidget(self.password_input)

        self.error_label = QLabel()
        self.error_label.setObjectName("errorLabel")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        form.addWidget(self.error_label)

        buttons = QHBoxLayout()
        buttons.setSpacing(12)
        buttons.addStretch()
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setObjectName("secondaryButton")
        self.cancel_button.clicked.connect(lambda _checked=False: self._go_back())
        buttons.addWidget(self.cancel_button)
        self.unlock_button = QPushButton("Unlock vault")
        self.unlock_button.setObjectName("primaryButton")
        self.unlock_button.clicked.connect(
            lambda _checked=False: self._start_unlock()
        )
        buttons.addWidget(self.unlock_button)
        form.addLayout(buttons)
        layout.addWidget(self.form_card)

        self.success_panel = QFrame()
        self.success_panel.setObjectName("emptyState")
        success_layout = QVBoxLayout(self.success_panel)
        success_layout.setContentsMargins(32, 34, 32, 34)
        success_layout.setSpacing(14)
        self.success_title = QLabel("Vault unlocked")
        self.success_title.setObjectName("emptyTitle")
        self.success_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        success_layout.addWidget(self.success_title)
        self.success_description = QLabel()
        self.success_description.setObjectName("emptyDescription")
        self.success_description.setWordWrap(True)
        success_layout.addWidget(self.success_description)
        success_buttons = QHBoxLayout()
        success_buttons.setSpacing(12)
        self.mount_button = QPushButton("Mount vault")
        self.mount_button.setObjectName("primaryButton")
        self.mount_button.clicked.connect(
            lambda _checked=False: self.mount_requested.emit(
                self._unlocked_path or ""
            )
        )
        success_buttons.addWidget(self.mount_button)
        self.lock_button = QPushButton("Lock vault")
        self.lock_button.setObjectName("dangerButton")
        self.lock_button.clicked.connect(
            lambda _checked=False: self._request_lock()
        )
        success_buttons.addWidget(self.lock_button)
        self.view_dashboard_button = QPushButton("View Dashboard")
        self.view_dashboard_button.setObjectName("primaryButton")
        self.view_dashboard_button.clicked.connect(
            lambda _checked=False: self._go_back()
        )
        success_buttons.addWidget(self.view_dashboard_button)
        success_buttons.addStretch()
        success_layout.addLayout(success_buttons)
        self.success_panel.hide()
        layout.addWidget(self.success_panel, 1)
        layout.addStretch()

    def is_authenticating(self) -> bool:
        return self._worker is not None

    def refresh_vaults(self, entries, unlocked_paths=()) -> None:
        """Populate ready vault choices while preserving the current selection."""
        selected = self.vault_combo.currentData()
        self._unlocked_paths = {vault_path_key(path) for path in unlocked_paths}
        self._choice_keys = set()
        self._refreshing_choices = True
        try:
            self.vault_combo.clear()
            for entry in entries:
                key = vault_path_key(entry.path)
                if entry.status != "ready" and key not in self._unlocked_paths:
                    continue
                self._choice_keys.add(key)
                suffix = " (Unlocked)" if key in self._unlocked_paths else ""
                self.vault_combo.addItem(
                    f"{entry.name}{suffix} — {entry.path}", str(entry.path)
                )
            if selected:
                self.select_vault(selected)
        finally:
            self._refreshing_choices = False

        has_choices = self.vault_combo.count() > 0
        self.vault_combo.setEnabled(has_choices and not self.is_authenticating())
        self.unlock_button.setEnabled(has_choices and not self.is_authenticating())
        if not has_choices:
            self.vault_hint.setText(
                "No ready vaults are registered. Add a vault from Dashboard first."
            )
        elif self._choice_keys and self._choice_keys <= self._unlocked_paths:
            self.vault_hint.setText(
                "All ready vaults are unlocked. Select one to view its session, "
                "or use Lock on a dashboard card to clear it."
            )
        else:
            self.vault_hint.setText("Select a vault and enter its password.")
        self.display_selected_vault()

    def _vault_choice_changed(self, _index: int) -> None:
        if not self._refreshing_choices:
            self.password_input.clear()
            self.error_label.hide()
            self.display_selected_vault()

    def sync_unlocked_paths(self, unlocked_paths=None) -> None:
        """Refresh the locked/unlocked cache after a session changes elsewhere."""
        if unlocked_paths is None:
            unlocked_paths = self.sessions.keys()
        self._unlocked_paths = {vault_path_key(path) for path in unlocked_paths}

    def display_selected_vault(self) -> None:
        """Show either the selected unlocked session or its password form."""
        if self.is_authenticating():
            return
        path = self.vault_combo.currentData()
        session = None
        if path:
            session = self.sessions.get(vault_path_key(path))
        if session is None:
            self.unlocked_session = None
            self._unlocked_path = None
            self.success_panel.hide()
            self.form_card.show()
            self.error_label.hide()
            return
        self._display_success(session)

    def _display_success(self, session) -> None:
        self.unlocked_session = session
        self._unlocked_path = str(session.vault.path)
        self.password_input.clear()
        self.form_card.hide()
        self.success_panel.show()
        self.success_description.setText(
            f"{session.vault.path}\nThe data key is held only in memory. "
            "Mount the vault from Vault Manager."
        )
        self.mount_button.setEnabled(self._unlocked_path is not None)
        self.view_dashboard_button.setVisible(callable(self.on_back))

    def select_vault(self, path) -> bool:
        key = vault_path_key(path)
        for index in range(self.vault_combo.count()):
            if vault_path_key(self.vault_combo.itemData(index)) == key:
                self.vault_combo.setCurrentIndex(index)
                return True
        return False

    def _go_back(self) -> None:
        if self.is_authenticating():
            return
        self.password_input.clear()
        if callable(self.on_back):
            self.on_back()

    def _set_busy(self, busy: bool) -> None:
        for widget in (
            self.back_button,
            self.vault_combo,
            self.password_input,
            self.cancel_button,
            self.unlock_button,
        ):
            widget.setEnabled(not busy)
        self.unlock_button.setText("Authenticating..." if busy else "Unlock vault")

    def _start_unlock(self) -> None:
        if self.is_authenticating():
            return
        path = self.vault_combo.currentData()
        if not path:
            self._show_error("Select a registered vault.")
            return
        key = vault_path_key(path)
        self.sync_unlocked_paths()
        if key in self._unlocked_paths:
            self._show_error("This vault is already unlocked.")
            return
        password = self.password_input.text()
        if not password:
            self._show_error("Enter the vault password.")
            return

        self.error_label.hide()
        self._set_busy(True)
        self._worker = AuthenticateVaultWorker(Path(path), password)
        # The worker owns its reference now; do not retain another copy in the
        # password field while the background operation is running.
        self.password_input.clear()
        self._worker.finished.connect(self._authentication_finished)
        self._worker.start()

    def _authentication_finished(self) -> None:
        worker = self._worker
        if worker is None:
            return
        try:
            if worker.error:
                self.password_input.clear()
                self._show_error(worker.error)
                self.authentication_failed.emit()
            elif worker.session is None:
                self.password_input.clear()
                self._show_error("Authentication did not return a session.")
                self.authentication_failed.emit()
            else:
                session = worker.session
                worker.session = None
                self._show_success(session)
        finally:
            self._worker = None
            self._set_busy(False)
            worker.deleteLater()
            # Let the main window resume any deferred security operation only
            # after the authentication worker has released its reference.
            self.authentication_settled.emit()

    def _show_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.show()

    def _show_success(self, session) -> None:
        key = vault_path_key(session.vault.path)
        existing = self.sessions.get(key)
        if existing is not None and existing is not session:
            existing.clear()
        self.sessions[key] = session
        self._unlocked_paths.add(key)
        self._display_success(session)
        self.unlocked.emit(session)

    def _request_lock(self) -> None:
        """Ask the main window to unmount before clearing this session."""
        if self.is_authenticating():
            return
        path = self._unlocked_path
        if path:
            self.lock_requested.emit(path)
        else:
            self.lock(notify=False)

    def lock(self, notify: bool = True) -> None:
        """Clear the current session key and optionally notify the main window."""
        if self.is_authenticating():
            return
        session = self.unlocked_session
        path = self._unlocked_path
        key = vault_path_key(path) if path else None
        self.unlocked_session = None
        self._unlocked_path = None
        if key is not None and self.sessions.get(key) is session:
            del self.sessions[key]
        self._unlocked_paths.discard(key)
        if session is not None:
            session.clear()
        self.success_panel.hide()
        self.form_card.show()
        self.password_input.clear()
        self.error_label.hide()
        if notify and path:
            self.lock_requested.emit(path)

    def clear_session_for_path(self, path) -> None:
        if self._unlocked_path and vault_path_key(
            self._unlocked_path
        ) == vault_path_key(path):
            self.lock(notify=False)
