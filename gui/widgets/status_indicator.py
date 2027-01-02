"""Small status dot and label used by the dashboard and future screens."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QWidget


class StatusIndicator(QWidget):
    """Display a text status with a color-coded dot."""

    def __init__(self, text: str = "Ready", status: str = "ready", parent=None):
        super().__init__(parent)
        self.setObjectName("statusIndicator")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self.dot = QFrame()
        self.dot.setObjectName("statusDot")
        self.dot.setFixedSize(8, 8)
        layout.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)

        self.label = QLabel(text)
        self.label.setObjectName("statusText")
        layout.addWidget(self.label)
        layout.addStretch()
        self.set_status(text, status)

    def set_status(self, text: str, status: str = "ready") -> None:
        self.label.setText(text)
        self.dot.setProperty("status", status)
        self.dot.style().unpolish(self.dot)
        self.dot.style().polish(self.dot)
        self.dot.update()
