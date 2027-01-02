"""Security preferences screen for the desktop application."""
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from gui.services.security_settings import (
    AUTO_LOCK_OPTIONS,
    SecuritySettings,
)


class SettingsPage(QWidget):
    """Edit and save security behavior without exposing credential fields."""

    save_requested = Signal(object)

    def __init__(self, settings=None, on_back=None, parent=None):
        super().__init__(parent)
        self.setObjectName("settingsPage")
        self.on_back = on_back

        layout = QVBoxLayout(self)
        layout.setContentsMargins(34, 30, 34, 30)
        layout.setSpacing(20)

        header = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(4)
        title = QLabel("Settings")
        title.setObjectName("pageTitle")
        subtitle = QLabel("Security behavior")
        subtitle.setObjectName("pageSubtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        header.addLayout(titles, 1)
        self.back_button = QPushButton("Back to Dashboard")
        self.back_button.setObjectName("secondaryButton")
        self.back_button.clicked.connect(lambda _checked=False: self._go_back())
        header.addWidget(self.back_button)
        layout.addLayout(header)

        card = QFrame()
        card.setObjectName("formCard")
        form = QVBoxLayout(card)
        form.setContentsMargins(24, 24, 24, 24)
        form.setSpacing(12)

        auto_lock_label = QLabel("Lock unlocked vaults after inactivity")
        auto_lock_label.setObjectName("formLabel")
        form.addWidget(auto_lock_label)
        self.auto_lock_combo = QComboBox()
        self.auto_lock_combo.setObjectName("settingsCombo")
        labels = {
            0: "Off",
            5: "5 minutes",
            15: "15 minutes",
            30: "30 minutes",
        }
        for minutes in AUTO_LOCK_OPTIONS:
            self.auto_lock_combo.addItem(labels[minutes], minutes)
        self.auto_lock_combo.currentIndexChanged.connect(self._update_hints)
        form.addWidget(self.auto_lock_combo)
        self.auto_lock_hint = QLabel()
        self.auto_lock_hint.setObjectName("formHint")
        self.auto_lock_hint.setWordWrap(True)
        form.addWidget(self.auto_lock_hint)

        self.unmount_mounted_checkbox = QCheckBox(
            "Unmount mounted vaults before automatic locking"
        )
        self.unmount_mounted_checkbox.setObjectName("securityCheckBox")
        self.unmount_mounted_checkbox.toggled.connect(self._update_hints)
        form.addWidget(self.unmount_mounted_checkbox)
        self.unmount_mounted_hint = QLabel(
            "When enabled, each drive is unmounted and its key is cleared only "
            "after unmount completes. If disabled, mounted vaults remain unlocked "
            "and are skipped by automatic locking."
        )
        self.unmount_mounted_hint.setObjectName("formHint")
        self.unmount_mounted_hint.setWordWrap(True)
        form.addWidget(self.unmount_mounted_hint)

        privacy_note = QLabel(
            "Only these preferences are saved. Passwords, data keys, and "
            "unlocked-session state are never written to settings."
        )
        privacy_note.setObjectName("formHint")
        privacy_note.setWordWrap(True)
        form.addWidget(privacy_note)

        self.error_label = QLabel()
        self.error_label.setObjectName("errorLabel")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        form.addWidget(self.error_label)
        self.status_label = QLabel()
        self.status_label.setObjectName("formHint")
        self.status_label.setWordWrap(True)
        self.status_label.hide()
        form.addWidget(self.status_label)

        buttons = QHBoxLayout()
        buttons.setSpacing(12)
        buttons.addStretch()
        self.save_button = QPushButton("Save preferences")
        self.save_button.setObjectName("primaryButton")
        self.save_button.clicked.connect(
            lambda _checked=False: self.save_requested.emit(
                self.selected_settings()
            )
        )
        buttons.addWidget(self.save_button)
        form.addLayout(buttons)
        layout.addWidget(card)
        layout.addStretch()

        self.apply_settings(settings or SecuritySettings())

    def selected_settings(self) -> SecuritySettings:
        return SecuritySettings(
            auto_lock_minutes=self.auto_lock_combo.currentData(),
            unmount_mounted_on_auto_lock=(
                self.unmount_mounted_checkbox.isChecked()
            ),
        )

    def apply_settings(self, settings: SecuritySettings) -> None:
        index = self.auto_lock_combo.findData(settings.auto_lock_minutes)
        self.auto_lock_combo.setCurrentIndex(max(index, 0))
        self.unmount_mounted_checkbox.setChecked(
            settings.unmount_mounted_on_auto_lock
        )
        self.error_label.hide()
        self.status_label.hide()
        self._update_hints()

    def show_saved(self) -> None:
        self.error_label.hide()
        self.status_label.setText("Security preferences saved.")
        self.status_label.show()

    def show_error(self, message: str) -> None:
        self.status_label.hide()
        self.error_label.setText(message)
        self.error_label.show()

    def _update_hints(self, *_args) -> None:
        minutes = self.auto_lock_combo.currentData()
        if minutes:
            self.auto_lock_hint.setText(
                f"Keyboard or mouse activity resets the {minutes}-minute timer."
            )
        else:
            self.auto_lock_hint.setText(
                "Automatic locking is off. Lock vaults manually or close the app."
            )
        if not self.unmount_mounted_checkbox.isChecked():
            self.unmount_mounted_hint.setText(
                "Mounted vaults are skipped by automatic locking and remain "
                "unlocked until you lock them manually."
            )
        else:
            self.unmount_mounted_hint.setText(
                "Each drive is unmounted and its key is cleared only after "
                "unmount completes."
            )

    def _go_back(self) -> None:
        if callable(self.on_back):
            self.on_back()
