"""Main desktop window, sidebar navigation, and vault registry dashboard."""
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from gui.resources import resource_path
from gui.services.vault_registry import (
    VaultRegistry,
    VaultRegistryError,
    vault_path_key,
)
from gui.windows.create_vault import CreateVaultPage
from gui.windows.dashboard import DashboardPage
from gui.windows.unlock_vault import UnlockVaultPage


class PlaceholderPage(QWidget):
    """A navigation destination for a screen implemented in a later stage."""

    def __init__(self, title: str, description: str, on_back, parent=None):
        super().__init__(parent)
        self.setObjectName(title.lower().replace(" ", "") + "Page")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(34, 30, 34, 30)
        outer.addStretch()

        card = QFrame()
        card.setObjectName("emptyState")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(34, 34, 34, 34)
        card_layout.setSpacing(14)

        title_label = QLabel(title)
        title_label.setObjectName("pageTitle")
        card_layout.addWidget(title_label)
        description_label = QLabel(description)
        description_label.setObjectName("placeholderDescription")
        description_label.setWordWrap(True)
        card_layout.addWidget(description_label)

        back_button = QPushButton("Back to Dashboard")
        back_button.setObjectName("secondaryButton")
        back_button.clicked.connect(lambda _checked=False: on_back())
        card_layout.addWidget(back_button, 0, Qt.AlignmentFlag.AlignLeft)

        outer.addWidget(card)
        outer.addStretch()


class MainWindow(QMainWindow):
    """Application shell with sidebar navigation and vault management pages."""

    _NAVIGATION = (
        ("dashboard", "Dashboard"),
        ("create", "Create Vault"),
        ("unlock", "Unlock Vault"),
        ("manager", "Vault Manager"),
        ("settings", "Settings"),
    )

    def __init__(self, parent=None, registry=None):
        super().__init__(parent)
        self.setObjectName("mainWindow")
        self.setWindowTitle("LEXZEE VAULT - Encrypted storage")
        self.setWindowIcon(QIcon(resource_path("icons/arx.svg")))
        self.resize(1280, 800)
        self.setMinimumSize(1024, 680)

        self._pages = {}
        self._rows = {}
        self._current_key = "dashboard"
        self.registry = registry if registry is not None else VaultRegistry()
        self.registry_error = None
        try:
            self.registry.load()
        except VaultRegistryError as exc:
            self.registry_error = str(exc)
        self.unlocked_sessions = {}

        central = QWidget()
        central.setObjectName("centralWidget")
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.sidebar_container = QFrame()
        self.sidebar_container.setObjectName("sidebarContainer")
        self.sidebar_container.setFixedWidth(250)
        self.sidebar_layout = QVBoxLayout(self.sidebar_container)
        self.sidebar_layout.setContentsMargins(18, 24, 18, 20)
        self.sidebar_layout.setSpacing(14)
        self._build_brand()
        self.sidebar_layout.addSpacing(12)

        section = QLabel("WORKSPACE")
        section.setObjectName("sidebarSection")
        self.sidebar_layout.addWidget(section)

        self.sidebar = QListWidget()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.sidebar_layout.addWidget(self.sidebar, 1)
        self._build_sidebar_engine_card()
        root.addWidget(self.sidebar_container)

        self.content = QWidget()
        self.content.setObjectName("contentArea")
        content_layout = QVBoxLayout(self.content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        self.page_stack = QStackedWidget()
        self.page_stack.setObjectName("pageStack")
        content_layout.addWidget(self.page_stack)
        root.addWidget(self.content, 1)

        self._build_pages()
        self.sidebar.currentRowChanged.connect(self._on_navigation_changed)
        self.sidebar.setCurrentRow(0)
        self.refresh_dashboard()

    @property
    def current_page_key(self) -> str:
        return self._current_key

    def _build_brand(self) -> None:
        brand = QHBoxLayout()
        brand.setSpacing(12)
        icon_label = QLabel()
        icon_label.setObjectName("brandIcon")
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_label.setFixedSize(42, 42)
        pixmap = QIcon(resource_path("icons/arx.svg")).pixmap(32, 32)
        if pixmap.isNull():
            icon_label.setText("LV")
        else:
            icon_label.setPixmap(pixmap)
        brand.addWidget(icon_label)

        names = QVBoxLayout()
        names.setSpacing(2)
        title = QLabel("LEXZEE VAULT")
        title.setObjectName("brandTitle")
        subtitle = QLabel("Encrypted storage")
        subtitle.setObjectName("brandSubtitle")
        names.addWidget(title)
        names.addWidget(subtitle)
        brand.addLayout(names, 1)
        self.sidebar_layout.addLayout(brand)

    def _build_sidebar_engine_card(self) -> None:
        self.sidebar_layout.addStretch()
        card = QFrame()
        card.setObjectName("engineCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(4)
        eyebrow = QLabel("GUI FOUNDATION")
        eyebrow.setObjectName("sidebarEyebrow")
        note = QLabel("Core engine unchanged")
        note.setObjectName("sidebarNote")
        note.setWordWrap(True)
        layout.addWidget(eyebrow)
        layout.addWidget(note)
        self.sidebar_layout.addWidget(card)

    def _build_sidebar(self) -> None:
        for row, (key, title) in enumerate(self._NAVIGATION):
            item = QListWidgetItem(title)
            item.setData(Qt.ItemDataRole.UserRole, key)
            self.sidebar.addItem(item)
            self._rows[key] = row

    def _build_pages(self) -> None:
        # Populate row metadata before the initial current-row signal is sent.
        self._build_sidebar()
        self.dashboard = DashboardPage()
        self._add_page("dashboard", self.dashboard)
        self.dashboard.create_requested.connect(lambda: self.navigate_to("create"))
        self.dashboard.unlock_requested.connect(lambda: self._open_unlock_page())
        self.dashboard.unlock_path_requested.connect(self._open_unlock_page)
        self.dashboard.lock_requested.connect(self._lock_vault)
        self.dashboard.add_requested.connect(self._add_vault)
        self.dashboard.refresh_requested.connect(self._reload_registry)
        self.dashboard.remove_requested.connect(self._remove_vault)

        self.create_vault_page = CreateVaultPage(
            registry=self.registry,
            on_back=lambda: self.navigate_to("dashboard"),
        )
        self.create_vault_page.created.connect(self._on_vault_created)
        self._add_page("create", self.create_vault_page)

        self.unlock_vault_page = UnlockVaultPage(
            registry=self.registry,
            on_back=lambda: self.navigate_to("dashboard"),
            sessions=self.unlocked_sessions,
        )
        self.unlock_vault_page.unlocked.connect(self._on_vault_unlocked)
        self.unlock_vault_page.lock_requested.connect(self._lock_vault)
        self.unlock_vault_page.authentication_failed.connect(
            self.refresh_dashboard
        )
        self._add_page("unlock", self.unlock_vault_page)

        destinations = (
            (
                "manager",
                "Vault Manager",
                "Mounting and additional vault management will be connected "
                "in a later GUI stage.",
            ),
            (
                "settings",
                "Settings",
                "Application preferences and security options will be added in "
                "a later GUI stage.",
            ),
        )
        for key, title, description in destinations:
            page = PlaceholderPage(
                title, description, lambda: self.navigate_to("dashboard")
            )
            self._add_page(key, page)

    def _open_unlock_page(self, path: str = "") -> None:
        self.navigate_to("unlock")
        if path:
            self.unlock_vault_page.select_vault(path)
            self.unlock_vault_page.display_selected_vault()

    def _add_vault(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self, "Register existing vault", str(Path.home())
        )
        if not selected:
            return
        try:
            self.registry.add(selected)
        except VaultRegistryError as exc:
            QMessageBox.warning(self, "Unable to register vault", str(exc))
            return
        self.registry_error = None
        self.refresh_dashboard()

    def _remove_vault(self, path: str) -> None:
        if vault_path_key(path) in self.unlocked_sessions:
            QMessageBox.warning(
                self,
                "Lock vault before removing",
                "Lock this vault before removing it from the registry.",
            )
            return
        answer = QMessageBox.question(
            self,
            "Remove registered vault",
            f"Remove {path} from the registry?\nVault files will not be deleted.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.registry.remove(path)
        except VaultRegistryError as exc:
            QMessageBox.warning(self, "Unable to remove vault", str(exc))
            return
        self.registry_error = None
        self.refresh_dashboard()

    def _reload_registry(self) -> None:
        try:
            self.registry.load()
            self.registry_error = None
        except VaultRegistryError as exc:
            self.registry_error = str(exc)
        self.refresh_dashboard()

    def refresh_dashboard(self) -> None:
        error = self.registry_error
        try:
            entries = self.registry.entries()
        except VaultRegistryError as exc:
            entries = []
            error = str(exc)
        self.dashboard.set_entries(
            entries, error, unlocked_paths=self.unlocked_sessions.keys()
        )

    def _on_vault_created(self, _path: str) -> None:
        self.registry_error = None
        self.refresh_dashboard()

    def _on_vault_unlocked(self, session) -> None:
        key = vault_path_key(session.vault.path)
        existing = self.unlocked_sessions.get(key)
        if existing is not None and existing is not session:
            existing.clear()
        self.unlocked_sessions[key] = session
        self.refresh_dashboard()

    def _lock_vault(self, path: str) -> None:
        key = vault_path_key(path)
        session = self.unlocked_sessions.pop(key, None)
        if session is not None:
            session.clear()
        self.unlock_vault_page.clear_session_for_path(path)
        self.unlock_vault_page.sync_unlocked_paths(self.unlocked_sessions.keys())
        self.refresh_dashboard()

    def lock_all_vaults(self) -> None:
        self.unlock_vault_page.lock(notify=False)
        for session in self.unlocked_sessions.values():
            session.clear()
        self.unlocked_sessions.clear()
        self.unlock_vault_page.sync_unlocked_paths()
        self.refresh_dashboard()

    def _add_page(self, key: str, page: QWidget) -> None:
        self._pages[key] = page
        self.page_stack.addWidget(page)

    def _show_page(self, key: str) -> None:
        self._current_key = key
        self.page_stack.setCurrentWidget(self._pages[key])

    def _on_navigation_changed(self, row: int) -> None:
        item = self.sidebar.item(row)
        if item is None:
            return
        key = item.data(Qt.ItemDataRole.UserRole)
        if key in self._pages:
            self._show_page(key)

    def closeEvent(self, event) -> None:
        create_page = getattr(self, "create_vault_page", None)
        if create_page is not None and create_page.is_creating():
            QMessageBox.information(
                self,
                "Vault creation in progress",
                "Please wait for vault creation to finish before closing.",
            )
            event.ignore()
            return
        unlock_page = getattr(self, "unlock_vault_page", None)
        if unlock_page is not None and unlock_page.is_authenticating():
            QMessageBox.information(
                self,
                "Authentication in progress",
                "Please wait for authentication to finish before closing.",
            )
            event.ignore()
            return
        if self.unlocked_sessions:
            answer = QMessageBox.question(
                self,
                "Lock and close?",
                "Lock unlocked vaults and clear their in-memory keys, then close?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.lock_all_vaults()
        super().closeEvent(event)

    def navigate_to(self, key: str) -> None:
        """Navigate to a page by its stable navigation key."""
        if key not in self._rows:
            raise KeyError(key)
        if key == "unlock":
            self.unlock_vault_page.refresh_vaults(
                self.registry.entries(), self.unlocked_sessions.keys()
            )
        row = self._rows[key]
        if self.sidebar.currentRow() == row:
            self._show_page(key)
        else:
            self.sidebar.setCurrentRow(row)
