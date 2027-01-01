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
    """Show a vault path and current status, with a registration removal action."""

    remove_requested = Signal(str)

    def __init__(self, entry, parent=None):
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
        detail = QLabel(entry.detail)
        detail.setObjectName("vaultDetail")
        detail.setWordWrap(True)
        details.addWidget(detail)
        layout.addLayout(details, 1)

        status = StatusIndicator(entry.status_label, entry.status)
        layout.addWidget(status, 0, Qt.AlignmentFlag.AlignTop)

        remove_button = QPushButton("Remove")
        remove_button.setObjectName("dangerButton")
        remove_button.setToolTip("Remove this vault from the registry; files are kept")
        remove_button.clicked.connect(
            lambda _checked=False: self.remove_requested.emit(str(entry.path))
        )
        layout.addWidget(remove_button, 0, Qt.AlignmentFlag.AlignVCenter)
