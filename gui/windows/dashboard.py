"""Dashboard foundation screen with an explicit empty vault state."""
from PySide6.QtCore import Signal, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from gui.resources import resource_path
from gui.widgets.status_indicator import StatusIndicator


class DashboardPage(QWidget):
    """Display foundation information without registering or opening vaults."""

    create_requested = Signal()
    unlock_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("dashboardPage")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(34, 30, 34, 30)
        layout.setSpacing(24)

        header = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(4)
        title = QLabel("Dashboard")
        title.setObjectName("pageTitle")
        subtitle = QLabel("Your encrypted storage at a glance")
        subtitle.setObjectName("pageSubtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        header.addLayout(titles, 1)
        header.addWidget(
            StatusIndicator("GUI ready", "ready"), 0, Qt.AlignmentFlag.AlignTop
        )
        layout.addLayout(header)

        summary = QHBoxLayout()
        summary.setSpacing(16)
        summary.addWidget(self._summary_card("VAULTS", "0", "Registered vaults"))
        summary.addWidget(self._summary_card("FILESYSTEM", "WinFsp", "Not mounted"))
        summary.addWidget(
            self._summary_card("SECURITY", "AES-256-GCM", "Storage protected")
        )
        layout.addLayout(summary)

        empty = QFrame()
        empty.setObjectName("emptyState")
        empty_layout = QVBoxLayout(empty)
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
            "Your vaults will appear here. Registration and vault operations "
            "are added in the next GUI stages."
        )
        empty_description.setObjectName("emptyDescription")
        empty_description.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_description.setWordWrap(True)
        empty_layout.addWidget(empty_description)

        actions = QHBoxLayout()
        actions.setSpacing(12)
        actions.addStretch()
        self.create_button = QPushButton("Create vault")
        self.create_button.setObjectName("primaryButton")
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
        layout.addWidget(empty, 1)

        footer = QLabel("Encrypted storage  ·  Protected  ·  Local vault engine")
        footer.setObjectName("footerNote")
        footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(footer)

    @staticmethod
    def _summary_card(title_text: str, value_text: str, note_text: str) -> QFrame:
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
        return card
