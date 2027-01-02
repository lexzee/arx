"""Main desktop window, sidebar navigation, and vault registry dashboard."""
from pathlib import Path

from PySide6.QtCore import QEvent, QProcess, QTimer, QUrl, Qt
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QApplication,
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
from gui.services.file_service import FileServiceError, MountedFileStore
from gui.services.mount_service import (
    VaultMount,
    mount_supported,
    normalize_mountpoint,
)
from gui.services.security_settings import (
    SecuritySettings,
    SecuritySettingsError,
    SecuritySettingsStore,
)
from gui.services.vault_registry import (
    VaultRegistry,
    VaultRegistryError,
    vault_path_key,
)
from gui.windows.create_vault import CreateVaultPage
from gui.windows.dashboard import DashboardPage
from gui.windows.file_browser import FileBrowserPage
from gui.windows.settings_page import SettingsPage
from gui.windows.unlock_vault import UnlockVaultPage
from gui.windows.vault_manager import VaultManagerPage
from gui.workers.file_worker import FileOperationWorker
from gui.workers.mount_worker import MountVaultWorker, UnmountVaultWorker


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
        ("browser", "File Browser"),
        ("settings", "Settings"),
    )

    def __init__(
        self,
        parent=None,
        registry=None,
        settings_store=None,
        file_store_factory=None,
    ):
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
        self.settings_store = (
            settings_store if settings_store is not None else SecuritySettingsStore()
        )
        self.settings_error = None
        try:
            self.security_settings = self.settings_store.load()
        except SecuritySettingsError as exc:
            # Use safe defaults if a damaged preference file cannot be read.
            self.security_settings = SecuritySettings()
            self.settings_error = str(exc)
        self.unlocked_sessions = {}
        self.mounted_vaults = {}
        # Public alias for callers that want to inspect active mount records.
        self.mounts = self.mounted_vaults
        self._mount_workers = {}
        self._unmount_workers = {}
        self._file_workers = {}
        self.file_store_factory = file_store_factory or (
            lambda mount: MountedFileStore(mount.mountpoint)
        )
        self._pending_locks = set()
        self._lock_all_when_ready = False
        self._close_when_ready = False
        self._auto_lock_pending = False
        self.auto_lock_timer = QTimer(self)
        self.auto_lock_timer.setSingleShot(True)
        self.auto_lock_timer.timeout.connect(self._request_auto_lock)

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
        application = QApplication.instance()
        if application is not None:
            # Activity anywhere in the application resets the inactivity timer.
            application.installEventFilter(self)
        self._sync_auto_lock_timer()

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
        self.unlock_vault_page.mount_requested.connect(self._open_manager_page)
        self.unlock_vault_page.authentication_failed.connect(
            self.refresh_dashboard
        )
        self.unlock_vault_page.authentication_settled.connect(
            self._maybe_run_auto_lock
        )
        self._add_page("unlock", self.unlock_vault_page)

        self.vault_manager_page = VaultManagerPage(
            sessions=self.unlocked_sessions,
            mounts=self.mounted_vaults,
            on_back=lambda: self.navigate_to("dashboard"),
        )
        self.manager_page = self.vault_manager_page
        self.vault_manager_page.mount_requested.connect(self._mount_vault)
        self.vault_manager_page.unmount_requested.connect(self._unmount_vault)
        self.vault_manager_page.browse_requested.connect(
            self._open_file_browser_page
        )
        self._add_page("manager", self.vault_manager_page)

        self.file_browser_page = FileBrowserPage(
            sessions=self.unlocked_sessions,
            mounts=self.mounted_vaults,
            on_back=lambda: self.navigate_to("dashboard"),
        )
        self.file_browser_page.operation_requested.connect(
            self._request_file_operation
        )
        self.file_browser_page.external_open_requested.connect(
            self._open_file_externally
        )
        self._add_page("browser", self.file_browser_page)

        self.settings_page = SettingsPage(
            settings=self.security_settings,
            on_back=lambda: self.navigate_to("dashboard"),
        )
        self.settings_page.save_requested.connect(self._save_security_settings)
        if self.settings_error:
            self.settings_page.show_error(self.settings_error)
        self._add_page("settings", self.settings_page)

    def _open_unlock_page(self, path: str = "") -> None:
        self.navigate_to("unlock")
        if path:
            self.unlock_vault_page.select_vault(path)
            self.unlock_vault_page.display_selected_vault()

    def _open_manager_page(self, path: str = "") -> None:
        self.navigate_to("manager")
        if path:
            self.vault_manager_page.select_vault(path)
            self._refresh_manager()

    def _open_file_browser_page(self, path: str = "") -> None:
        if path:
            self.file_browser_page.select_vault(path, notify=False)
        self.navigate_to("browser")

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

    def _manager_busy_paths(self):
        return (
            set(self._mount_workers)
            | set(self._unmount_workers)
            | set(self._file_workers)
        )

    def _refresh_manager(self) -> None:
        page = getattr(self, "vault_manager_page", None)
        if page is not None:
            page.refresh_vaults(
                self.unlocked_sessions,
                self.mounted_vaults,
                busy_paths=self._manager_busy_paths(),
            )

    def _refresh_file_browser(self) -> None:
        page = getattr(self, "file_browser_page", None)
        if page is not None:
            page.refresh_vaults(
                self.unlocked_sessions,
                self.mounted_vaults,
                busy_paths=self._manager_busy_paths(),
            )

    def _refresh_mount_state(self) -> None:
        self.refresh_dashboard()
        self._refresh_manager()
        self._refresh_file_browser()
        self._sync_auto_lock_timer()
        if self._current_key == "browser":
            self.file_browser_page.open_selected_vault()

    def _save_security_settings(self, settings: SecuritySettings) -> bool:
        try:
            self.settings_store.save(settings)
        except SecuritySettingsError as exc:
            self.settings_page.show_error(str(exc))
            return False
        self.security_settings = settings
        self.settings_error = None
        self.settings_page.show_saved()
        if not settings.auto_lock_minutes:
            self._auto_lock_pending = False
            self.auto_lock_timer.stop()
        else:
            self._restart_auto_lock_timer()
        return True

    def _reject_file_request(self, request, message: str) -> None:
        self.file_browser_page.complete_operation(request, None, message)
        self.file_browser_page.show_error(message)

    def _request_file_operation(self, request) -> None:
        """Start one mounted-file operation while preserving mount safety."""
        key = vault_path_key(request.vault_path)
        if self._file_workers:
            self._reject_file_request(
                request, "Wait for the current file operation to finish."
            )
            return
        if self._lock_all_when_ready or self._close_when_ready:
            self._reject_file_request(
                request, "Wait for vault cleanup to finish before file operations."
            )
            return
        if self._mount_workers or self._unmount_workers:
            self._reject_file_request(
                request, "Wait for the mount operation to finish."
            )
            return
        mount = self.mounted_vaults.get(key)
        session = self.unlocked_sessions.get(key)
        if (
            mount is None
            or session is None
            or session.vault is None
            or session.data_key is None
        ):
            self._reject_file_request(
                request, "Mount and unlock the vault before browsing files."
            )
            return
        try:
            store = self.file_store_factory(mount)
        except Exception as exc:
            self._reject_file_request(
                request, f"Unable to open the mounted vault: {exc}"
            )
            return
        worker = FileOperationWorker(store, request)
        self._file_workers[key] = worker
        worker.finished.connect(
            lambda key=key, worker=worker: self._file_operation_finished(
                key, worker
            )
        )
        self._refresh_file_browser()
        try:
            worker.start()
        except Exception as exc:
            self._file_workers.pop(key, None)
            worker.clear()
            worker.deleteLater()
            self._reject_file_request(
                request, f"Unable to start the file operation: {exc}"
            )
            self._refresh_file_browser()

    def _open_file_externally(
        self, vault_path: str, relative_path: str, program: str = ""
    ) -> bool:
        """Open a validated mounted file with an OS application.

        External applications can keep WinFsp handles open.  The status message
        tells the user to close them before unmounting; the existing unmount
        safeguards still preserve the session if the native unmount fails.
        """
        key = vault_path_key(vault_path)
        if (
            self._file_workers
            or self._mount_workers
            or self._unmount_workers
            or self._lock_all_when_ready
            or self._close_when_ready
            or self._auto_lock_pending
        ):
            self.file_browser_page.show_error(
                "Wait for vault cleanup or file operations to finish."
            )
            return False
        mount = self.mounted_vaults.get(key)
        session = self.unlocked_sessions.get(key)
        if (
            mount is None
            or session is None
            or session.vault is None
            or session.data_key is None
        ):
            self.file_browser_page.show_error(
                "Mount and unlock the vault before opening files externally."
            )
            return False
        try:
            store = self.file_store_factory(mount)
            native_path = store.native_path(relative_path)
            if not native_path.is_file():
                raise FileServiceError("The file does not exist.")
            native = str(native_path)
            if program:
                # Pass arguments as a list; never construct a shell command.
                result = QProcess.startDetached(program, [native])
                started = result[0] if isinstance(result, tuple) else result
            else:
                started = QDesktopServices.openUrl(
                    QUrl.fromLocalFile(native)
                )
        except (FileServiceError, OSError, ValueError) as exc:
            self.file_browser_page.show_error(
                f"Unable to open file externally: {exc}"
            )
            return False
        except Exception:
            self.file_browser_page.show_error(
                "Unable to open file externally."
            )
            return False
        if not started:
            self.file_browser_page.show_error(
                "The operating system could not open this file. "
                "Try Open with… and choose an application."
            )
            return False
        self.file_browser_page.status_label.setText(
            "Opened externally. Use Refresh after changes; close the external "
            "application before unmounting."
        )
        return True

    def _file_operation_finished(self, key: str, worker) -> None:
        if self._file_workers.get(key) is not worker:
            return
        self._file_workers.pop(key, None)
        request = worker.request
        try:
            self.file_browser_page.complete_operation(
                request, worker.result, worker.error
            )
        finally:
            worker.clear()
            worker.deleteLater()
            self._refresh_file_browser()
            self._maybe_run_auto_lock()

    def eventFilter(self, watched, event) -> bool:
        if event.type() in (
            QEvent.Type.MouseButtonPress,
            QEvent.Type.KeyPress,
            QEvent.Type.Wheel,
        ):
            self.note_user_activity()
        return super().eventFilter(watched, event)

    def note_user_activity(self) -> None:
        """Restart inactivity locking after genuine keyboard/mouse activity."""
        if (
            self._auto_lock_pending
            or self._lock_all_when_ready
            or self._close_when_ready
        ):
            return
        self._restart_auto_lock_timer()

    def _restart_auto_lock_timer(self) -> None:
        if (
            self._auto_lock_pending
            or self._lock_all_when_ready
            or self._close_when_ready
            or not self.unlocked_sessions
            or not self.security_settings.auto_lock_minutes
        ):
            self.auto_lock_timer.stop()
            return
        self.auto_lock_timer.start(
            self.security_settings.auto_lock_minutes * 60 * 1000
        )

    def _sync_auto_lock_timer(self) -> None:
        """Start a timer for a new session without resetting an existing one."""
        if (
            self._auto_lock_pending
            or self._lock_all_when_ready
            or self._close_when_ready
            or not self.unlocked_sessions
            or not self.security_settings.auto_lock_minutes
        ):
            self.auto_lock_timer.stop()
        elif not self.auto_lock_timer.isActive():
            self.auto_lock_timer.start(
                self.security_settings.auto_lock_minutes * 60 * 1000
            )

    def _request_auto_lock(self) -> None:
        if not self.unlocked_sessions or not self.security_settings.auto_lock_minutes:
            return
        # A timeout is a security operation, not user activity.  Do not let
        # subsequent events cancel it while cleanup is in progress.
        self._auto_lock_pending = True
        self.auto_lock_timer.stop()
        self._maybe_run_auto_lock()

    def _maybe_run_auto_lock(self) -> None:
        if not self._auto_lock_pending:
            return
        if self._lock_all_when_ready or self._close_when_ready:
            self._auto_lock_pending = False
            return
        if (
            self.unlock_vault_page.is_authenticating()
            or self._mount_workers
            or self._file_workers
        ):
            # A key must remain available until any in-flight operation has
            # finished.  Worker completion signals call this method again.
            return
        if self.security_settings.unmount_mounted_on_auto_lock:
            self._auto_lock_pending = False
            if not self.lock_all_vaults():
                # A race with a worker can be retried from its completion
                # signal without ever clearing a key prematurely.
                self._auto_lock_pending = True
            return

        # Optional mounted-vault cleanup preference: locked sessions are those
        # which are not mounted or already being unmounted.  Mounted sessions
        # remain unlocked rather than risking an active filesystem.
        for key in list(self.unlocked_sessions):
            if key in self.mounted_vaults or key in self._unmount_workers:
                continue
            self._clear_session(key)
        self._auto_lock_pending = False
        self._sync_auto_lock_timer()

    def refresh_dashboard(self) -> None:
        error = self.registry_error
        try:
            entries = self.registry.entries()
        except VaultRegistryError as exc:
            entries = []
            error = str(exc)
        self.dashboard.set_entries(
            entries,
            error,
            unlocked_paths=self.unlocked_sessions.keys(),
            mounted_paths=self.mounted_vaults.keys(),
            mountpoints={
                key: mount.mountpoint
                for key, mount in self.mounted_vaults.items()
            },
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
        self._refresh_mount_state()
        self._restart_auto_lock_timer()

    def _mount_vault(self, path: str, mountpoint: str) -> bool:
        """Start a background mount for an unlocked vault."""
        key = vault_path_key(path)
        if self._file_workers:
            self.vault_manager_page.show_error(
                "Wait for the file operation to finish before mounting."
            )
            return False
        session = self.unlocked_sessions.get(key)
        if session is None or session.vault is None or session.data_key is None:
            self.vault_manager_page.show_error(
                "Unlock the vault before mounting it."
            )
            return False
        if key in self._mount_workers or key in self._unmount_workers:
            self.vault_manager_page.show_error(
                "Wait for the current mount operation to finish."
            )
            return False
        if key in self.mounted_vaults:
            self.vault_manager_page.show_error("This vault is already mounted.")
            return False
        try:
            mountpoint = normalize_mountpoint(mountpoint)
        except ValueError as exc:
            self.vault_manager_page.show_error(str(exc))
            return False
        if not mount_supported():
            self.vault_manager_page.show_error(
                "Mounting is only available on Windows."
            )
            return False
        if any(
            mount.mountpoint == mountpoint
            for mount in self.mounted_vaults.values()
        ):
            self.vault_manager_page.show_error(
                f"Drive {mountpoint} is already in use."
            )
            return False

        worker = MountVaultWorker(session, mountpoint)
        self._mount_workers[key] = worker
        worker.finished.connect(
            lambda key=key, worker=worker: self._mount_finished(key, worker)
        )
        self._refresh_mount_state()
        worker.start()
        return True

    def _mount_finished(self, key: str, worker) -> None:
        if self._mount_workers.get(key) is not worker:
            return
        self._mount_workers.pop(key, None)
        filesystem = worker.filesystem
        try:
            if worker.error:
                self.vault_manager_page.show_error(worker.error)
            elif filesystem is None:
                self.vault_manager_page.show_error(
                    "Mounting did not return a filesystem."
                )
            else:
                session = self.unlocked_sessions.get(key)
                if (
                    session is None
                    or session.data_key is None
                    or key in self.mounted_vaults
                ):
                    # The finally block stops a mount that completed after its
                    # session or destination became invalid.
                    self.vault_manager_page.show_error(
                        "The vault or drive changed before mounting completed."
                    )
                else:
                    self.mounted_vaults[key] = VaultMount(
                        Path(worker.path), worker.mountpoint, filesystem
                    )
                    worker.filesystem = None
                    self.vault_manager_page.clear_error()
        finally:
            if worker.filesystem is not None:
                try:
                    worker.filesystem.stop()
                except Exception:
                    pass
                worker.filesystem = None
            worker.deleteLater()
            self._refresh_mount_state()
            self._maybe_finish_lock_all()
            self._maybe_run_auto_lock()

    def _unmount_vault(self, path: str, lock_after: bool = False) -> bool:
        """Stop a mount, optionally clearing its session after it stops."""
        key = vault_path_key(path)
        if self._file_workers:
            self.vault_manager_page.show_error(
                "Wait for the file operation to finish before unmounting."
            )
            return False
        if key in self._mount_workers:
            if lock_after:
                self.vault_manager_page.show_error(
                    "Wait for mounting to finish before locking."
                )
            return False
        if key in self._unmount_workers:
            if lock_after:
                self._pending_locks.add(key)
                self._refresh_mount_state()
            return True

        mount = self.mounted_vaults.get(key)
        if mount is None:
            if lock_after:
                self._clear_session(key)
            return True
        if lock_after:
            self._pending_locks.add(key)
        worker = UnmountVaultWorker(
            mount.filesystem, mount.path, mount.mountpoint
        )
        self._unmount_workers[key] = worker
        worker.finished.connect(
            lambda key=key, worker=worker: self._unmount_finished(key, worker)
        )
        self._refresh_mount_state()
        worker.start()
        return True

    def _unmount_finished(self, key: str, worker) -> None:
        if self._unmount_workers.get(key) is not worker:
            return
        self._unmount_workers.pop(key, None)
        mount = self.mounted_vaults.get(key)
        try:
            if worker.error:
                # A failed cleanup requires an explicit retry.  Do not leave an
                # automatic lock request pending and immediately retry it.
                self._auto_lock_pending = False
                # Preserve the mount record for recovery after a failed stop.
                if mount is None and worker.filesystem is not None:
                    self.mounted_vaults[key] = VaultMount(
                        worker.path, worker.mountpoint, worker.filesystem
                    )
                    worker.filesystem = None
                self.vault_manager_page.show_error(worker.error)
                if self._lock_all_when_ready or self._close_when_ready:
                    # Do not lock keys or close while a filesystem may still
                    # be active.  The user can retry after addressing the error.
                    self._lock_all_when_ready = False
                    self._close_when_ready = False
                    self._pending_locks.clear()
                else:
                    self._pending_locks.discard(key)
            else:
                self.mounted_vaults.pop(key, None)
                worker.filesystem = None
                if not (self._lock_all_when_ready or self._close_when_ready):
                    if key in self._pending_locks:
                        self._pending_locks.discard(key)
                        self._clear_session(key)
                self.vault_manager_page.clear_error()
        finally:
            worker.filesystem = None
            worker.deleteLater()
            self._refresh_mount_state()
            self._maybe_finish_lock_all()
            self._maybe_run_auto_lock()

    def _clear_session(self, key: str) -> bool:
        if self._file_workers:
            return False
        session = self.unlocked_sessions.pop(key, None)
        path = session.path if session is not None and session.path else key
        if session is not None:
            session.clear()
        self.unlock_vault_page.clear_session_for_path(path)
        self.unlock_vault_page.sync_unlocked_paths(self.unlocked_sessions.keys())
        self._pending_locks.discard(key)
        self._refresh_mount_state()
        return True

    def _clear_all_sessions(self) -> bool:
        if self.unlock_vault_page.is_authenticating() or self._file_workers:
            return False
        self.unlock_vault_page.lock(notify=False)
        for session in list(self.unlocked_sessions.values()):
            session.clear()
        self.unlocked_sessions.clear()
        self._pending_locks.clear()
        self._auto_lock_pending = False
        self.unlock_vault_page.sync_unlocked_paths()
        self._refresh_mount_state()
        return True

    def _maybe_finish_lock_all(self) -> None:
        if not (self._lock_all_when_ready or self._close_when_ready):
            return
        if self._mount_workers or self._unmount_workers or self.mounted_vaults:
            return
        if self.unlock_vault_page.is_authenticating():
            return
        self._lock_all_when_ready = False
        self._pending_locks.clear()
        if not self._clear_all_sessions():
            self._lock_all_when_ready = True
            return
        if self._close_when_ready:
            self._close_when_ready = False
            self.close()

    def _lock_vault(self, path: str) -> bool:
        if self.unlock_vault_page.is_authenticating():
            self.vault_manager_page.show_error(
                "Wait for authentication to finish before locking."
            )
            return False
        key = vault_path_key(path)
        if self._file_workers:
            self.vault_manager_page.show_error(
                "Wait for the file operation to finish before locking."
            )
            return False
        if key in self._mount_workers:
            self.vault_manager_page.show_error(
                "Wait for mounting to finish before locking."
            )
            return False
        if key in self._unmount_workers:
            self._pending_locks.add(key)
            self._refresh_mount_state()
            return True
        if key in self.mounted_vaults:
            return self._unmount_vault(key, lock_after=True)
        return self._clear_session(key)

    def lock_all_vaults(self) -> bool:
        """Unmount all mounts before clearing every in-memory session key."""
        if self.unlock_vault_page.is_authenticating():
            self.vault_manager_page.show_error(
                "Wait for authentication to finish before locking."
            )
            return False
        if self._mount_workers or self._file_workers:
            self.vault_manager_page.show_error(
                "Wait for mount or file operations to finish before locking."
            )
            return False
        if self._lock_all_when_ready:
            return True
        if not self.mounted_vaults and not self._unmount_workers:
            return self._clear_all_sessions()

        self._lock_all_when_ready = True
        self._pending_locks.update(self.mounted_vaults.keys())
        self._pending_locks.update(self._unmount_workers.keys())
        for key in list(self.mounted_vaults):
            if not self._unmount_vault(key, lock_after=True):
                self._lock_all_when_ready = False
                self._pending_locks.clear()
                return False
        self._refresh_mount_state()
        self._maybe_finish_lock_all()
        return True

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
            if key == "browser":
                self._refresh_file_browser()
                self.file_browser_page.open_selected_vault()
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
        if self._mount_workers:
            QMessageBox.information(
                self,
                "Mount in progress",
                "Please wait for mounting to finish before closing.",
            )
            event.ignore()
            return
        if self._file_workers:
            QMessageBox.information(
                self,
                "File operation in progress",
                "Please wait for the file operation to finish before closing.",
            )
            event.ignore()
            return
        if self._close_when_ready:
            event.ignore()
            return
        if self._lock_all_when_ready:
            # A lock-all operation is already unmounting filesystems.  Let it
            # finish and close afterwards instead of starting duplicate stops.
            self._close_when_ready = True
            event.ignore()
            return
        if (
            self.mounted_vaults
            or self._unmount_workers
            or self.unlocked_sessions
        ):
            if self.mounted_vaults:
                title = "Unmount and close?"
                message = (
                    "Unmount all mounted vaults, lock unlocked vaults, and "
                    "clear their in-memory keys, then close?"
                )
            else:
                title = "Lock and close?"
                message = (
                    "Lock unlocked vaults and clear their in-memory keys, "
                    "then close?"
                )
            answer = QMessageBox.question(
                self,
                title,
                message,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self._close_when_ready = True
            if not self.lock_all_vaults():
                self._close_when_ready = False
                event.ignore()
                return
            if self._lock_all_when_ready:
                event.ignore()
                return
            self._close_when_ready = False
        super().closeEvent(event)

    def navigate_to(self, key: str) -> None:
        """Navigate to a page by its stable navigation key."""
        if key not in self._rows:
            raise KeyError(key)
        if key == "unlock":
            self.unlock_vault_page.refresh_vaults(
                self.registry.entries(), self.unlocked_sessions.keys()
            )
        elif key == "manager":
            self._refresh_manager()
        elif key == "browser":
            self._refresh_file_browser()
            self.file_browser_page.open_selected_vault()
        row = self._rows[key]
        if self.sidebar.currentRow() == row:
            self._show_page(key)
        else:
            self.sidebar.setCurrentRow(row)
