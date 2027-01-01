"""Dashboard with persistent vault registration and current location status."""
from PySide6.QtCore import Signal, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from gui.resources import resource_path
from gui.services.vault_registry import vault_path_key
from gui.widgets.status_indicator import StatusIndicator
from gui.widgets.vault_card import VaultCard


class DashboardPage(QWidget):
    """Display registered vaults and their unlock/mount status."""

    create_requested = Signal()
    unlock_requested = Signal()
    unlock_path_requested = Signal(str)
    lock_requested = Signal(str)
    add_requested = Signal()
    refresh_requested = Signal()
    remove_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("dashboardPage")
        self.entries = []
        self.unlocked_paths = set()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(34, 30, 34, 30)
        layout.setSpacing(20)

        header = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(4)
        title = QLabel("Dashboard")
        title.setObjectName("pageTitle")
        subtitle = QLabel("Registered vaults and their current status")
        subtitle.setObjectName("pageSubtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        header.addLayout(titles, 1)
        self.status_indicator = StatusIndicator("Registry ready", "ready")
        header.addWidget(
            self.status_indicator, 0, Qt.AlignmentFlag.AlignTop
        )
        layout.addLayout(header)

        self.error_label = QLabel()
        self.error_label.setObjectName("errorLabel")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        layout.addWidget(self.error_label)

        summary = QHBoxLayout()
        summary.setSpacing(16)
        vault_card, self.vault_count_value = self._summary_card(
            "VAULTS", "0", "Registered vaults"
        )
        summary.addWidget(vault_card)
        filesystem_card, self.filesystem_value = self._summary_card(
            "FILESYSTEM", "WinFsp", "Not mounted"
        )
        self.filesystem_note = filesystem_card.findChild(QLabel, "cardNote")
        summary.addWidget(filesystem_card)
        security_card, _ = self._summary_card(
            "SECURITY", "AES-256-GCM", "Storage protected"
        )
        summary.addWidget(security_card)
        layout.addLayout(summary)

        list_header = QHBoxLayout()
        list_title = QLabel("Registered vaults")
        list_title.setObjectName("sectionTitle")
        list_header.addWidget(list_title, 1)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setObjectName("secondaryButton")
        self.refresh_button.clicked.connect(
            lambda _checked=False: self.refresh_requested.emit()
        )
        list_header.addWidget(self.refresh_button)
        self.add_button = QPushButton("Add vault")
        self.add_button.setObjectName("primaryButton")
        self.add_button.clicked.connect(
            lambda _checked=False: self.add_requested.emit()
        )
        list_header.addWidget(self.add_button)
        layout.addLayout(list_header)

        self.vault_list = QListWidget()
        self.vault_list.setObjectName("vaultList")
        self.vault_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.vault_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.vault_list.setSpacing(10)
        self.vault_list.hide()
        layout.addWidget(self.vault_list, 1)

        self.empty_state = QFrame()
        self.empty_state.setObjectName("emptyState")
        empty_layout = QVBoxLayout(self.empty_state)
        empty_layout.setContentsMargins(32, 34, 32, 34)
        empty_layout.setSpacing(14)

        icon_label = QLabel()
        icon_label.setObjectName("emptyIcon")
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pixmap = QIcon(resource_path("icons/arx.svg")).pixmap(64, 64)
        if pixmap.isNull():
            icon_label.setText("LV")
        else:
            icon_label.setPixmap(pixmap)
        empty_layout.addWidget(icon_label, 0, Qt.AlignmentFlag.AlignHCenter)

        empty_title = QLabel("No vaults registered yet")
        empty_title.setObjectName("emptyTitle")
        empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(empty_title)

        empty_description = QLabel(
            "Add an existing vault folder, or choose Create vault to make a new "
            "one. Select Unlock to authenticate a registered vault."
        )
        empty_description.setObjectName("emptyDescription")
        empty_description.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_description.setWordWrap(True)
        empty_layout.addWidget(empty_description)

        actions = QHBoxLayout()
        actions.setSpacing(12)
        actions.addStretch()
        self.empty_add_button = QPushButton("Add vault")
        self.empty_add_button.setObjectName("primaryButton")
        self.empty_add_button.clicked.connect(
            lambda _checked=False: self.add_requested.emit()
        )
        actions.addWidget(self.empty_add_button)
        self.create_button = QPushButton("Create vault")
        self.create_button.setObjectName("secondaryButton")
        self.create_button.clicked.connect(
            lambda _checked=False: self.create_requested.emit()
        )
        actions.addWidget(self.create_button)
        self.unlock_button = QPushButton("Unlock vault")
        self.unlock_button.setObjectName("secondaryButton")
        self.unlock_button.clicked.connect(
            lambda _checked=False: self.unlock_requested.emit()
        )
        actions.addWidget(self.unlock_button)
        actions.addStretch()
        empty_layout.addLayout(actions)
        layout.addWidget(self.empty_state, 1)

        footer = QLabel("Encrypted storage  ·  Protected  ·  Local vault engine")
        footer.setObjectName("footerNote")
        footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(footer)

    @staticmethod
    def _summary_card(title_text: str, value_text: str, note_text: str):
        card = QFrame()
        card.setObjectName("summaryCard")
        card.setMinimumHeight(116)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(5)

        title = QLabel(title_text)
        title.setObjectName("cardTitle")
        value = QLabel(value_text)
        value.setObjectName("cardValue")
        note = QLabel(note_text)
        note.setObjectName("cardNote")
        layout.addWidget(title)
        layout.addWidget(value)
        layout.addWidget(note)
        layout.addStretch()
        return card, value

    def set_entries(
        self,
        entries,
        error: str | None = None,
        unlocked_paths=(),
        mounted_paths=(),
        mountpoints=None,
    ) -> None:
        """Refresh cards and summary values from current registry entries."""
        self.entries = list(entries)
        self.unlocked_paths = {
            vault_path_key(path) for path in unlocked_paths
        }
        self.mounted_paths = {
            vault_path_key(path) for path in mounted_paths
        }
        self.mountpoints = {
            vault_path_key(path): mountpoint
            for path, mountpoint in dict(mountpoints or {}).items()
        }
        self.vault_count_value.setText(str(len(self.entries)))
        self.filesystem_note.setText(
            f"{len(self.mounted_paths)} mounted"
            if self.mounted_paths
            else "Not mounted"
        )
        self.vault_list.clear()
        for entry in self.entries:
            item = QListWidgetItem()
            key = vault_path_key(entry.path)
            mounted = key in self.mounted_paths
            card = VaultCard(
                entry,
                unlocked=key in self.unlocked_paths,
                mounted=mounted,
                mountpoint=self.mountpoints.get(key, ""),
            )
            card.remove_requested.connect(self.remove_requested.emit)
            card.unlock_requested.connect(self.unlock_path_requested.emit)
            card.lock_requested.connect(self.lock_requested.emit)
            item.setSizeHint(card.sizeHint())
            self.vault_list.addItem(item)
            self.vault_list.setItemWidget(item, card)

        has_entries = bool(self.entries)
        self.vault_list.setVisible(has_entries)
        self.empty_state.setVisible(not has_entries)
        if not self.entries:
            self.status_indicator.set_status("Registry ready", "ready")
        elif all(entry.status == "ready" for entry in self.entries):
            self.status_indicator.set_status(
                f"{len(self.entries)} ready", "ready"
            )
        else:
            self.status_indicator.set_status("Attention required", "locked")

        if error:
            self.error_label.setText(error)
            self.error_label.show()
        else:
            self.error_label.clear()
            self.error_label.hide()
