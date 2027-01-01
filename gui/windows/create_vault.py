"""Create-vault form with validation and background engine execution."""
from pathlib import Path

from PySide6.QtCore import Signal, Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from gui.services.vault_registry import VaultRegistry, VaultRegistryError
from gui.workers.create_worker import CreateVaultWorker


PASSWORD_REQUIREMENT = (
    "Use at least 12 characters, including at least one letter and one number."
)


def validate_password(password: str, confirmation: str) -> list[str]:
    """Return user-facing password validation errors without storing them."""
    errors = []
    if len(password) < 12:
        errors.append("Password must be at least 12 characters long.")
    if not any(character.isalpha() for character in password) or not any(
        character.isdigit() for character in password
    ):
        errors.append("Password must include at least one letter and one number.")
    if password != confirmation:
        errors.append("Passwords do not match.")
    return errors


class CreateVaultPage(QWidget):
    """Create and register a vault without authenticating or mounting it."""

    created = Signal(str)

    def __init__(self, registry=None, on_back=None, parent=None):
        super().__init__(parent)
        self.setObjectName("createVaultPage")
        self.registry = registry if registry is not None else VaultRegistry()
        self.on_back = on_back
        self._worker = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(34, 30, 34, 30)
        layout.setSpacing(20)

        header = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(4)
        title = QLabel("Create Vault")
        title.setObjectName("pageTitle")
        subtitle = QLabel("Create a new encrypted vault")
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

        destination_label = QLabel("Vault folder")
        destination_label.setObjectName("formLabel")
        form.addWidget(destination_label)
        destination_row = QHBoxLayout()
        destination_row.setSpacing(10)
        self.destination_input = QLineEdit()
        self.destination_input.setObjectName("formInput")
        self.destination_input.setPlaceholderText(
            "Select an empty folder or enter a new folder path"
        )
        destination_row.addWidget(self.destination_input, 1)
        self.browse_button = QPushButton("Browse...")
        self.browse_button.setObjectName("secondaryButton")
        self.browse_button.clicked.connect(lambda _checked=False: self._browse())
        destination_row.addWidget(self.browse_button)
        form.addLayout(destination_row)
        destination_hint = QLabel(
            "The folder must be empty if it already exists. You can enter a path "
            "that does not exist yet."
        )
        destination_hint.setObjectName("formHint")
        destination_hint.setWordWrap(True)
        form.addWidget(destination_hint)

        password_label = QLabel("Password")
        password_label.setObjectName("formLabel")
        form.addWidget(password_label)
        self.password_input = QLineEdit()
        self.password_input.setObjectName("formInput")
        self.password_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_input.setPlaceholderText("Enter password")
        form.addWidget(self.password_input)

        confirmation_label = QLabel("Confirm password")
        confirmation_label.setObjectName("formLabel")
        form.addWidget(confirmation_label)
        self.confirmation_input = QLineEdit()
        self.confirmation_input.setObjectName("formInput")
        self.confirmation_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.confirmation_input.setPlaceholderText("Enter password again")
        self.confirmation_input.returnPressed.connect(self._start_creation)
        form.addWidget(self.confirmation_input)

        requirement = QLabel(PASSWORD_REQUIREMENT)
        requirement.setObjectName("formHint")
        requirement.setWordWrap(True)
        form.addWidget(requirement)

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
        self.create_button = QPushButton("Create vault")
        self.create_button.setObjectName("primaryButton")
        self.create_button.clicked.connect(lambda _checked=False: self._start_creation())
        buttons.addWidget(self.create_button)
        form.addLayout(buttons)
        layout.addWidget(self.form_card)

        self.success_panel = QFrame()
        self.success_panel.setObjectName("emptyState")
        success_layout = QVBoxLayout(self.success_panel)
        success_layout.setContentsMargins(32, 34, 32, 34)
        success_layout.setSpacing(14)
        self.success_title = QLabel("Vault created")
        self.success_title.setObjectName("emptyTitle")
        self.success_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        success_layout.addWidget(self.success_title)
        self.success_description = QLabel()
        self.success_description.setObjectName("emptyDescription")
        self.success_description.setWordWrap(True)
        success_layout.addWidget(self.success_description)
        success_buttons = QHBoxLayout()
        success_buttons.setSpacing(12)
        self.create_another_button = QPushButton("Create another")
        self.create_another_button.setObjectName("secondaryButton")
        self.create_another_button.clicked.connect(
            lambda _checked=False: self._reset_form()
        )
        success_buttons.addWidget(self.create_another_button)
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

    def is_creating(self) -> bool:
        return self._worker is not None

    def _browse(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self,
            "Select vault storage folder",
            self.destination_input.text() or str(Path.home()),
        )
        if selected:
            self.destination_input.setText(selected)

    def _go_back(self) -> None:
        if self.is_creating():
            return
        self.password_input.clear()
        self.confirmation_input.clear()
        if callable(self.on_back):
            self.on_back()

    def _start_creation(self) -> None:
        if self.is_creating():
            return
        destination = self.destination_input.text().strip()
        errors = []
        if not destination:
            errors.append("Select or enter a vault folder.")
        errors.extend(
            validate_password(
                self.password_input.text(), self.confirmation_input.text()
            )
        )
        if errors:
            self._show_error(" ".join(errors))
            return

        self.error_label.hide()
        self._set_busy(True)
        self._worker = CreateVaultWorker(
            Path(destination).expanduser(), self.password_input.text()
        )
        self._worker.finished.connect(self._creation_finished)
        self._worker.start()

    def _set_busy(self, busy: bool) -> None:
        for widget in (
            self.back_button,
            self.browse_button,
            self.destination_input,
            self.password_input,
            self.confirmation_input,
            self.cancel_button,
            self.create_button,
        ):
            widget.setEnabled(not busy)
        self.create_button.setText("Creating..." if busy else "Create vault")

    def _creation_finished(self) -> None:
        worker = self._worker
        if worker is None:
            return
        try:
            if worker.error:
                self._show_error(worker.error)
            elif worker.vault is None:
                self._show_error("Vault creation did not return a vault.")
            else:
                self._show_success(worker.vault)
        finally:
            self._worker = None
            self._set_busy(False)
            worker.deleteLater()

    def _show_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.show()

    def _show_success(self, vault) -> None:
        self.password_input.clear()
        self.confirmation_input.clear()
        registration_error = None
        try:
            self.registry.add(vault.path)
        except VaultRegistryError as exc:
            registration_error = str(exc)

        self.form_card.hide()
        self.success_panel.show()
        if registration_error:
            self.success_description.setText(
                f"Vault created at {vault.path}, but it could not be registered: "
                f"{registration_error}"
            )
        else:
            self.success_description.setText(
                f"{vault.path}\nThe vault is registered. Unlock it from the "
                "Dashboard; mounting is available in a later GUI stage."
            )
        self.view_dashboard_button.setVisible(callable(self.on_back))
        self.created.emit(str(vault.path))

    def _reset_form(self) -> None:
        self.success_panel.hide()
        self.form_card.show()
        self.destination_input.clear()
        self.password_input.clear()
        self.confirmation_input.clear()
        self.error_label.hide()
        self._set_busy(False)
