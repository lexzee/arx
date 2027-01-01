"""Dashboard card for one registered vault location."""
from PySide6.QtCore import Signal, Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from gui.widgets.status_indicator import StatusIndicator


class VaultCard(QWidget):
    """Show vault status and registration, unlock, lock, and removal actions."""

    remove_requested = Signal(str)
    unlock_requested = Signal(str)
    lock_requested = Signal(str)

    def __init__(self, entry, parent=None, unlocked: bool = False):
        super().__init__(parent)
        self.setObjectName("vaultCard")
        self.setMinimumHeight(112)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(16)

        details = QVBoxLayout()
        details.setSpacing(4)
        name = QLabel(entry.name)
        name.setObjectName("vaultName")
        details.addWidget(name)
        path = QLabel(str(entry.path))
        path.setObjectName("vaultPath")
        path.setToolTip(str(entry.path))
        path.setWordWrap(True)
        details.addWidget(path)
        detail = QLabel(
            "Unlocked · Mounting comes in Stage 5" if unlocked else entry.detail
        )
        detail.setObjectName("vaultDetail")
        detail.setWordWrap(True)
        details.addWidget(detail)
        layout.addLayout(details, 1)

        status = StatusIndicator(
            "Unlocked" if unlocked else entry.status_label,
            "ready" if unlocked else entry.status,
        )
        layout.addWidget(status, 0, Qt.AlignmentFlag.AlignTop)

        self.unlock_button = QPushButton("Unlock")
        self.unlock_button.setObjectName("unlockButton")
        self.unlock_button.clicked.connect(
            lambda _checked=False: self.unlock_requested.emit(str(entry.path))
        )
        layout.addWidget(self.unlock_button)

        self.lock_button = QPushButton("Lock")
        self.lock_button.setObjectName("lockButton")
        self.lock_button.setToolTip("Clear the in-memory key; vault files are kept")
        self.lock_button.clicked.connect(
            lambda _checked=False: self.lock_requested.emit(str(entry.path))
        )
        layout.addWidget(self.lock_button)

        self.remove_button = QPushButton("Remove")
        self.remove_button.setObjectName("dangerButton")
        self.remove_button.setToolTip(
            "Remove this vault from the registry; files are kept"
        )
        self.remove_button.clicked.connect(
            lambda _checked=False: self.remove_requested.emit(str(entry.path))
        )
        layout.addWidget(self.remove_button)

        self.unlock_button.setText("View" if unlocked else "Unlock")
        self.unlock_button.setVisible(unlocked or entry.status == "ready")
        self.lock_button.setVisible(unlocked)
        self.remove_button.setVisible(not unlocked)
