"""Background mounted-file operations for the desktop GUI."""
from PySide6.QtCore import QThread

from gui.services.file_service import FileServiceError


class FileOperationWorker(QThread):
    """Run one mounted-file request without blocking the Qt UI thread."""

    def __init__(self, store, request, parent=None):
        super().__init__(parent)
        self.store = store
        self.request = request
        self.result = None
        self.error = None

    def run(self) -> None:
        request = self.request
        try:
            if self.store is None:
                raise FileServiceError("The mounted file store is unavailable.")
            operation = request.operation
            if operation == "list":
                self.result = self.store.list_directory(request.path)
            elif operation == "read":
                self.result = self.store.read_file(request.path)
            elif operation == "create_file":
                self.result = self.store.create_file(request.path, request.content)
            elif operation == "create_directory":
                self.result = self.store.create_directory(request.path)
            elif operation == "write_file":
                self.result = self.store.write_file(request.path, request.content)
            elif operation == "rename":
                self.result = self.store.rename(request.path, request.new_path)
            elif operation == "delete":
                self.result = self.store.delete(request.path, request.recursive)
            else:
                raise FileServiceError("Unknown file operation.")
        except FileServiceError as exc:
            self.error = str(exc) or "The file operation could not be completed."
        except (OSError, ValueError) as exc:
            self.error = str(exc) or "The file operation could not be completed."
        except Exception:
            self.error = "The file operation could not be completed."
        finally:
            # Plaintext edit buffers are temporary.  The page receives the
            # result before MainWindow calls clear(), then this buffer is wiped.
            if isinstance(request.content, bytearray):
                request.content.clear()
            self.store = None

    def clear(self) -> None:
        """Release plaintext result buffers after the GUI has consumed them."""
        if isinstance(self.result, bytearray):
            self.result.clear()
        self.result = None
        if isinstance(self.request.content, bytearray):
            self.request.content.clear()
        self.store = None
