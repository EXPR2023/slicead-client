import os
import sys
import time
import json
import shutil
import tempfile
from pathlib import Path
from PySide6.QtWidgets import (QMainWindow, QStackedWidget, QWidget,
                               QVBoxLayout, QApplication, QMessageBox)
from PySide6.QtCore import Qt, QEvent, QProcess, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QIcon, QKeySequence, QShortcut

from slicead.ui.bookshelf_view import BookshelfView
# 使用新的 Repository
from slicead.data.library_repository import LibraryRepository
from slicead.ui.widgets.custom_title_bar import CustomTitleBar
from slicead.ui.widgets.ocr_status_widget import OcrStatusWidget
from slicead.resources.paths import get_resource_path

# 引入新服务
from slicead.infrastructure.pdf_service import PdfService
from slicead.infrastructure.epub_service import EpubService
from slicead.application.knowledge.book_service import BookService
from slicead.application.toc.ocr_service import OcrService
try:
    from slicead.application.llm.llm_service import LlmService
except ImportError:
    LlmService = None  # type: ignore[assignment]
from slicead.application.exam.exam_mode_service import ExamModeService
from slicead.application.knowledge.rag_service import RagService
from slicead.application.knowledge.reference_service import ReferenceService
from slicead.application.utils.capability_service import CapabilityService
from slicead.application.utils.build_variant import is_vector_index_enabled, is_vector_retrieval_enabled
from slicead.application.utils.app_info import get_app_version_info
try:
    from slicead.application.sync.sync_service import SyncService, LocalMockSyncAdapter
except ImportError:
    # 公开版 stub：同步模块已排除，提供无操作实现
    class _StubSignal:  # type: ignore[no-redef]
        """Stub Qt Signal for public builds without sync capability."""
        def emit(self, *args: object, **kwargs: object) -> None:
            pass
        def connect(self, *args: object, **kwargs: object) -> None:
            pass

    class LocalMockSyncAdapter:  # type: ignore[no-redef]
        """No-op local adapter for public builds."""

    class SyncService:  # type: ignore[no-redef]
        """No-op sync service for public builds (sync modules excluded)."""
        def __init__(self, *args: object, **kwargs: object) -> None:
            self.adapter: object = None
            self.syncStatusChanged = _StubSignal()

        def is_sync_running(self) -> bool:
            return False

        def flush_before_exit(self) -> None:
            pass

try:
    from slicead.infrastructure.sync_http_adapter import HttpSyncBackendAdapter
except ImportError:
    # 公开版 stub：同步 HTTP 适配器已排除
    class HttpSyncBackendAdapter:  # type: ignore[no-redef]
        """No-op HTTP adapter for public builds (sync backend excluded)."""
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def login_account(self, *args: object, **kwargs: object) -> None:
            raise RuntimeError("Sync not available in public build")

        def register_account(self, *args: object, **kwargs: object) -> None:
            raise RuntimeError("Sync not available in public build")
from slicead.domain.models import SyncAccountSettings
from slicead.ui.widgets.wheel_filters import ComboBoxWheelBlockFilter
from slicead.ui.i18n import install_app_i18n, set_app_language

DEFAULT_SYNC_SERVER_URL = "https://slicead.net"


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        # [Fix] Bug #4: 添加 Minimize/Maximize/SystemMenu Hint 以便 Windows DWM 正确处理 Win+D 和任务栏行为
        self.setWindowFlags(
            Qt.WindowType.Window |
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.WindowSystemMenuHint |
            Qt.WindowType.WindowMinimizeButtonHint |
            Qt.WindowType.WindowMaximizeButtonHint |
            Qt.WindowType.WindowCloseButtonHint
        )
        self.setWindowTitle("Slicead")

        # [Fix] Win+D 后点击其他应用 slicead 强制跟随打开的问题：
        # FramelessWindowHint 最大化后，Windows DWM 对最小化状态追踪异常，
        # 导致其他应用激活时 slicead 被错误恢复。通过 nativeEvent 拦截
        # WM_ACTIVATE 消息，在窗口已最小化时阻止意外激活。
        self._is_minimized_by_user = False
        
        # 使用新的路径获取函数
        # 假设 assets 在项目根目录下，与 slicead 同级
        icon_path = get_resource_path("assets/sliceadsc.ico")
        self.setWindowIcon(QIcon(icon_path))
        
        self.setGeometry(100, 100, 1200, 800)

        central_widget = QWidget()
        self.main_layout = QVBoxLayout(central_widget)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.setSpacing(0)

        self.title_bar = CustomTitleBar(self)
        self.main_layout.addWidget(self.title_bar)

        # --- 初始化核心组件 (Data Layer) ---
        self.repository = LibraryRepository()
        self._active_local_profile_id = self.repository.get_profile_id()
        os.environ["SLICEAD_PROFILE_ID"] = self._active_local_profile_id
        app_instance = QApplication.instance()
        self.i18n = install_app_i18n(app_instance, self.repository) if isinstance(app_instance, QApplication) else None

        # --- 初始化应用服务 (App/Infra Layer) ---
        self.pdf_service = PdfService()
        self.epub_service = EpubService()
        self.book_service = BookService(self.repository, self.pdf_service) # Pass repo instead of data_manager
        self.llm_service = LlmService(self.repository) if LlmService is not None else None
        if self.llm_service is not None:
            self.exam_mode_service = ExamModeService(
                self.repository,
                pdf_service=self.pdf_service,
                llm_service=self.llm_service,
            )
            self.llm_service.exam_mode_service = self.exam_mode_service
        else:
            self.exam_mode_service = None
        self.rag_service = (
            RagService(self.repository, indexing_enabled=is_vector_index_enabled())
            if is_vector_retrieval_enabled()
            else None
        )
        self.reference_service = ReferenceService(self.repository)
        self.capability_service = CapabilityService()
        self._sync_degrade_message = ""
        self.sync_service = SyncService(
            self.repository,
            adapter=self._build_sync_adapter(),
            vector_service=getattr(self.rag_service, "vector_service", None),
            reference_cache_repository=getattr(self.llm_service, "reference_cache_repository", None),
            skill_registry=getattr(self.llm_service, "skill_registry", None),
        )
        self._last_logged_out_sync_username = ""
        self._pending_post_login_profile_context: dict | None = None
        self._is_shutting_down = False

        # 初始化 OCR 服务
        self.ocr_service = OcrService(self.repository)
        
        # 初始化 OCR 状态组件并添加到标题栏
        self.ocr_status = OcrStatusWidget(self.ocr_service, self.rag_service, self)
        self.title_bar.add_status_widget(self.ocr_status)

        self.stacked_widget = QStackedWidget()
        self.main_layout.addWidget(self.stacked_widget)
        self.setCentralWidget(central_widget)

        self._combo_wheel_filter = ComboBoxWheelBlockFilter(self)
        if isinstance(app_instance, QApplication):
            app_instance.installEventFilter(self._combo_wheel_filter)

        # --- 初始化子视图 (传入 self 以便子视图访问 app.services) ---
        self.bookshelf_view = BookshelfView(self)
        self.viewer_window = None

        self.stacked_widget.addWidget(self.bookshelf_view)
        self._last_theme_signature = ""

        # [Fix] 在 show_bookshelf() 之前应用主题，确保 BookCard 等子控件创建时
        # 已读取到夜间模式 opacity，从而使用 night_dim 后的文字色。
        self.reload_theme()

        self.show_bookshelf()

        # 应用全局快捷键
        self.apply_shortcuts()
        self.apply_language()

        if self._sync_degrade_message:
            QTimer.singleShot(0, lambda: self.sync_service.syncStatusChanged.emit(self._sync_degrade_message))

    def apply_language(self, language: str | None = None) -> None:
        if language is None:
            language = getattr(self.repository.get_style_settings(), "application_language", "zh")
        set_app_language(language, self.repository)
        if hasattr(self, "bookshelf_view"):
            self.bookshelf_view._update_sync_entry_buttons()
            self.bookshelf_view._update_toolbar_sync_status()

    def _build_sync_adapter(self):
        persisted = self.repository.get_sync_account_settings()
        persisted_url = str(getattr(persisted, "server_url", "")).strip()
        persisted_token = str(getattr(persisted, "session_token", "")).strip() or None

        base_url = str(os.environ.get("SYNC_SERVER_URL", "")).strip() or persisted_url or DEFAULT_SYNC_SERVER_URL
        if not base_url:
            return LocalMockSyncAdapter()

        timeout_raw = str(os.environ.get("SYNC_SERVER_TIMEOUT", "12")).strip()
        token = str(os.environ.get("SYNC_SERVER_TOKEN", "")).strip() or persisted_token
        username = str(os.environ.get("SYNC_USERNAME", "")).strip()
        password = str(os.environ.get("SYNC_PASSWORD", ""))
        try:
            timeout_seconds = float(timeout_raw)
        except ValueError:
            timeout_seconds = 5.0

        try:
            adapter = HttpSyncBackendAdapter(
                base_url=base_url,
                timeout_seconds=max(0.1, timeout_seconds),
                token=token,
            )

            # When no static token is provided, allow temporary env-based account auth as fallback.
            if not token and username and password:
                try:
                    adapter.login_account(username=username, password=password)
                except Exception:
                    adapter.register_account(username=username, password=password)
                    adapter.login_account(username=username, password=password)
            return adapter
        except Exception as exc:
            if persisted_token:
                cleaned = SyncAccountSettings(
                    str(getattr(persisted, "username", "")).strip(),
                    "",
                    base_url,
                    float(getattr(persisted, "last_login_at", 0.0) or 0.0),
                )
                self.repository.save_sync_account_settings(cleaned)
            self._sync_degrade_message = f"同步服务不可达，已降级为本地模式: {exc}"
            return LocalMockSyncAdapter()

    def _normalize_account_status(self, status: dict | None = None) -> dict:
        data = status if isinstance(status, dict) else {}
        raw_status = str(data.get("membership_status", "free") or "free").strip().lower()
        is_member = bool(data.get("is_member", raw_status in {"member", "premium", "pro", "cloud_pro", "cloud"}))
        try:
            expires_at = float(data.get("membership_expires_at", 0.0) or 0.0)
        except Exception:
            expires_at = 0.0
        try:
            quota_bytes = int(data.get("cloud_quota_bytes", data.get("quota_bytes", 100 * 1024 * 1024)) or (100 * 1024 * 1024))
        except Exception:
            quota_bytes = 100 * 1024 * 1024
        if is_member:
            quota_bytes = max(quota_bytes, 200 * 1024 * 1024)
        return {
            "membership_status": "member" if is_member else "free",
            "is_member": bool(is_member),
            "membership_expires_at": expires_at,
            "cloud_quota_bytes": max(1, quota_bytes),
        }

    def _fetch_sync_account_status(self, adapter) -> dict:
        get_status = getattr(adapter, "get_account_status", None)
        if not callable(get_status):
            return self._normalize_account_status(None)
        try:
            raw_status = get_status()
            return self._normalize_account_status(raw_status if isinstance(raw_status, dict) else None)
        except Exception:
            return self._normalize_account_status(None)

    def _persist_sync_account(self, username: str, token: str, base_url: str, account_status: dict | None = None):
        normalized_status = self._normalize_account_status(account_status)
        settings = SyncAccountSettings(
            str(username or "").strip(),
            str(token or "").strip(),
            str(base_url or "").strip(),
            time.time(),
            active_profile_id=str(self.repository.get_profile_id()),
            last_profile_id=str(self.repository.get_profile_id()),
            membership_status=str(normalized_status.get("membership_status", "free")),
            membership_expires_at=float(normalized_status.get("membership_expires_at", 0.0) or 0.0),
            cloud_quota_bytes=int(normalized_status.get("cloud_quota_bytes", 100 * 1024 * 1024) or (100 * 1024 * 1024)),
        )
        self.repository.save_sync_account_settings(settings)

    def get_sync_account_membership_status(self) -> dict:
        settings = self.repository.get_sync_account_settings()
        return self._normalize_account_status(
            {
                "membership_status": getattr(settings, "membership_status", "free"),
                "membership_expires_at": getattr(settings, "membership_expires_at", 0.0),
                "cloud_quota_bytes": getattr(settings, "cloud_quota_bytes", 100 * 1024 * 1024),
            }
        )

    def get_subscription_url(self) -> str:
        return self._portal_url("/subscription")

    def open_subscription_page(self) -> bool:
        url = self.get_subscription_url()
        return bool(QDesktopServices.openUrl(QUrl(url)))

    def _portal_url(self, path: str) -> str:
        clean_path = "/" + str(path or "").strip().lstrip("/")
        return self._resolve_sync_base_url().rstrip("/") + clean_path

    def get_terms_url(self) -> str:
        return self._portal_url("/terms")

    def get_copyright_url(self) -> str:
        return self._portal_url("/copyright")

    def get_download_page_url(self) -> str:
        return self._portal_url("/download")

    def get_update_manifest_url(self) -> str:
        return self._portal_url("/api/app/update")

    def get_app_version_info(self) -> dict[str, str]:
        return get_app_version_info()

    def launch_installer(self, installer_path: str) -> bool:
        path = Path(str(installer_path or "")).expanduser()
        if not path.exists():
            return False
        return bool(QProcess.startDetached(str(path), [], str(path.parent)))

    def launch_incremental_updater(self, patch_zip: str, target_version: str) -> bool:
        patch_path = Path(str(patch_zip or "")).expanduser()
        if not patch_path.exists():
            return False
        if bool(getattr(sys, "frozen", False)):
            app_dir = Path(sys.executable).resolve().parent
            main_exe = Path(sys.executable).resolve()
            source_updater = app_dir / "SliceadUpdater.exe"
            if not source_updater.exists():
                return False
            update_dir = Path(tempfile.gettempdir()) / "SliceadUpdates" / str(target_version or "latest")
            update_dir.mkdir(parents=True, exist_ok=True)
            updater_exe = update_dir / "SliceadUpdater.exe"
            shutil.copy2(source_updater, updater_exe)
            executable = updater_exe
            args = []
        else:
            app_dir = Path.cwd().resolve()
            main_exe = Path(sys.argv[0] if sys.argv else "main.py").resolve()
            executable = Path(sys.executable).resolve()
            updater_script = Path(__file__).resolve().parents[2] / "updater_main.py"
            update_dir = Path(tempfile.gettempdir()) / "SliceadUpdates" / str(target_version or "latest")
            update_dir.mkdir(parents=True, exist_ok=True)
            args = [str(updater_script)]
        config_path = update_dir / "updater_config.json"
        config = {
            "app_dir": str(app_dir),
            "main_exe": str(main_exe),
            "patch_zip": str(patch_path),
            "target_version": str(target_version or ""),
            "restart_after_update": True,
            "current_pid": os.getpid(),
            "state_dir": str(update_dir),
        }
        config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
        started = QProcess.startDetached(str(executable), [*args, "--config", str(config_path)], str(update_dir))
        if started:
            app_instance = QApplication.instance()
            if isinstance(app_instance, QApplication):
                app_instance.quit()
        return bool(started)

    def _switch_local_profile(self, profile_id: str) -> tuple[bool, str]:
        target = str(profile_id or "").strip()
        if not target:
            target = "__guest__"

        try:
            self.repository.switch_profile(target, save_current=True)
        except Exception as exc:
            return False, f"切换本地身份失败: {exc}"

        self._active_local_profile_id = self.repository.get_profile_id()
        os.environ["SLICEAD_PROFILE_ID"] = self._active_local_profile_id

        if hasattr(self, "llm_service") and self.llm_service is not None:
            self.llm_service.reset_cache_for_repository()

        return True, f"已切换到本地身份: {self._active_local_profile_id}"

    def on_sync_auth_succeeded_ui(self):
        # 登录/注册在工作线程执行，所有 QWidget 相关刷新统一在主线程收尾。
        if hasattr(self, "bookshelf_view"):
            self.bookshelf_view.refresh()

    def _load_profile_summary(self, profile_id: str) -> dict:
        profile = str(profile_id or "").strip() or "__guest__"
        try:
            probe = LibraryRepository(
                app_name=self.repository.app_name,
                profile_id=profile,
                enable_profile_isolation=True,
                persist_active_profile=False,
            )
            summary = probe.get_local_data_summary()
            summary["profile_id"] = profile
            return summary
        except Exception:
            return {
                "profile_id": profile,
                "books_count": 0,
                "missing_count": 0,
                "user_collections_count": 0,
                "bookmarks_count": 0,
                "has_data": False,
            }

    def consume_post_login_profile_context(self) -> dict | None:
        ctx = self._pending_post_login_profile_context
        self._pending_post_login_profile_context = None
        return dict(ctx) if isinstance(ctx, dict) else None

    def merge_profile_into_current_profile(self, source_profile_id: str) -> tuple[bool, str]:
        source_profile = str(source_profile_id or "").strip() or "__guest__"
        target_profile = str(self.repository.get_profile_id())
        if source_profile == target_profile:
            return False, "源身份与当前身份相同，无需合并"

        try:
            source_repo = LibraryRepository(
                app_name=self.repository.app_name,
                profile_id=source_profile,
                enable_profile_isolation=True,
                persist_active_profile=False,
            )
        except Exception as exc:
            return False, f"读取源身份失败: {exc}"

        merged_books = 0
        skipped_books = 0

        for path, source_book in source_repo.get_books_map().items():
            if self.repository.get_book(path) is not None:
                skipped_books += 1
                continue

            self.repository.upsert_book(
                path,
                last_page=int(getattr(source_book, "last_page", 0) or 0),
                zoom_factor=float(getattr(source_book, "zoom_factor", 1.0) or 1.0),
                structure_status=getattr(source_book, "structure_status", None),
                document_format=str(getattr(source_book, "document_format", "pdf") or "pdf"),
                last_location=str(getattr(source_book, "last_location", "") or ""),
            )

            copied_book = self.repository.get_book(path)
            if copied_book is not None:
                copied_book.created_at = float(getattr(source_book, "created_at", copied_book.created_at) or copied_book.created_at)
                copied_book.last_accessed = float(getattr(source_book, "last_accessed", copied_book.last_accessed) or copied_book.last_accessed)
                copied_book.file_inode = int(getattr(source_book, "file_inode", copied_book.file_inode) or copied_book.file_inode)
                copied_book.file_size = int(getattr(source_book, "file_size", copied_book.file_size) or copied_book.file_size)
                raw_stats = getattr(source_book, "interaction_stats", {})
                copied_book.interaction_stats = dict(raw_stats) if isinstance(raw_stats, dict) else {}
                copied_book.is_favorite = bool(getattr(source_book, "is_favorite", False))
                copied_book.custom_title = getattr(source_book, "custom_title", None)
                copied_book.rag_index_status = str(getattr(source_book, "rag_index_status", "none") or "none")
                copied_book.rag_indexed_at = float(getattr(source_book, "rag_indexed_at", 0.0) or 0.0)
                copied_book.rag_embedding_model = str(getattr(source_book, "rag_embedding_model", "") or "")
                copied_book.rag_index_version = int(getattr(source_book, "rag_index_version", 0) or 0)
                copied_book.rag_cross_book_enabled = bool(getattr(source_book, "rag_cross_book_enabled", True))
                copied_book.rag_chunks_count = int(getattr(source_book, "rag_chunks_count", 0) or 0)
                copied_book.document_format = str(getattr(source_book, "document_format", copied_book.document_format) or "pdf")
                copied_book.last_location = str(getattr(source_book, "last_location", "") or "")
                copied_book.related_book_ids = [
                    str(book_id).strip()
                    for book_id in getattr(source_book, "related_book_ids", [])
                    if str(book_id).strip() and str(book_id).strip() != str(getattr(copied_book, "book_id", "") or "").strip()
                ]

            src_bookmarks = source_repo.get_bookmarks(path)
            if src_bookmarks:
                self.repository.replace_bookmarks(path, src_bookmarks, save_immediately=False)

            src_toc_range = source_repo.get_toc_page_range(path, default="")
            if src_toc_range:
                self.repository.save_toc_page_range(path, src_toc_range)

            src_toc_expanded = source_repo.get_toc_expanded_state(path)
            if src_toc_expanded:
                self.repository.save_toc_expanded_state(path, src_toc_expanded)

            src_bm_collections = source_repo.get_bookmark_collections(path)
            if src_bm_collections:
                self.repository.save_bookmark_collections(path, src_bm_collections)

            merged_books += 1

        merged_collections = 0
        target_collections = self.repository.get_collections()
        target_by_name = {str(c.name): c for c in target_collections}
        for source_collection in source_repo.get_collections():
            if str(getattr(source_collection, "type", "")) == "system_folder":
                continue

            source_name = str(getattr(source_collection, "name", "")).strip()
            if not source_name:
                continue

            target_collection = target_by_name.get(source_name)
            if target_collection is None:
                created = self.repository.create_collection(source_name)
                if created:
                    target_collection = next((x for x in self.repository.get_collections() if x.name == source_name), None)
                    if target_collection is not None:
                        target_by_name[source_name] = target_collection

            if target_collection is None:
                continue

            for path in getattr(source_collection, "book_paths", []) or []:
                if self.repository.get_book(path) is not None:
                    self.repository.move_book_to_collection(path, target_collection.id)
            merged_collections += 1

        self.repository.save()
        return True, f"已合并 {merged_books} 本书（跳过 {skipped_books} 本同路径书籍），同步收纳集 {merged_collections} 个"

    def _activate_sync_adapter(self, adapter: HttpSyncBackendAdapter) -> tuple[bool, str]:
        self._sync_degrade_message = ""
        self.sync_service.adapter = adapter
        # 首次同步改为由 UI 层异步触发，避免登录流程阻塞主线程。
        return True, "登录成功，已连接云同步服务"

    @staticmethod
    def _friendly_sync_auth_error(prefix: str, exc: BaseException) -> str:
        detail = str(exc or "").strip()
        low = detail.lower()

        if "(401)" in detail or "invalid" in low or "bad token" in low:
            return f"{prefix}失败：账号或密码错误"
        if "(409)" in detail or "exists" in low:
            return f"{prefix}失败：账号已存在，请直接登录"
        if "超时" in detail:
            return f"{prefix}失败：连接同步服务超时，请稍后重试"
        if "tls" in low or "ssl" in low or "unexpected_eof_while_reading" in low or "握手失败" in detail:
            return f"{prefix}失败：与同步服务建立安全连接失败，请稍后重试或检查本机网络/系统时间"
        if "1010" in low or "被云端安全策略拦截" in detail:
            return f"{prefix}失败：当前网络被云端安全策略拦截，请切换网络或联系管理员放行"
        if "目标服务未启动或端口拒绝连接" in detail:
            return f"{prefix}失败：同步服务未启动或端口拒绝连接"
        if "无法连接同步服务" in detail:
            return f"{prefix}失败：无法连接同步服务，请检查服务地址和网络"
        if "(500)" in detail:
            return f"{prefix}失败：同步服务内部错误，请稍后重试"

        return f"{prefix}失败: {detail or '未知错误'}"

    def _resolve_sync_base_url(self) -> str:
        base_url = str(os.environ.get("SYNC_SERVER_URL", "")).strip()
        if not base_url:
            persisted = self.repository.get_sync_account_settings()
            base_url = str(getattr(persisted, "server_url", "")).strip()
        if not base_url:
            base_url = DEFAULT_SYNC_SERVER_URL
        return base_url

    def login_sync_account(self, username: str, password: str) -> tuple[bool, str]:
        clean_username = str(username or "").strip()
        clean_password = str(password or "")
        if not clean_username or not clean_password:
            return False, "请输入账号和密码"

        base_url = self._resolve_sync_base_url()
        if not base_url:
            return False, "未配置同步服务地址，请先设置 SYNC_SERVER_URL"

        timeout_raw = str(os.environ.get("SYNC_SERVER_TIMEOUT", "12")).strip()
        try:
            timeout_seconds = max(0.1, float(timeout_raw))
        except ValueError:
            timeout_seconds = 5.0

        try:
            adapter = HttpSyncBackendAdapter(base_url=base_url, timeout_seconds=timeout_seconds)
            token = adapter.login_account(username=clean_username, password=clean_password)

            source_profile_id = str(self.repository.get_profile_id())
            source_summary = self._load_profile_summary(source_profile_id)

            switched, switch_message = self._switch_local_profile(clean_username)
            if not switched:
                return False, switch_message

            account_status = self._fetch_sync_account_status(adapter)
            self._persist_sync_account(clean_username, token, base_url, account_status)
            os.environ["SYNC_USERNAME"] = clean_username
            os.environ["SYNC_SERVER_TOKEN"] = token
            ok, message = self._activate_sync_adapter(adapter)
            if ok:
                self._last_logged_out_sync_username = ""
                if source_profile_id != clean_username and bool(source_summary.get("has_data", False)):
                    self._pending_post_login_profile_context = {
                        "source_profile_id": source_profile_id,
                        "target_profile_id": clean_username,
                        "source_summary": source_summary,
                    }
            return ok, message
        except BaseException as exc:
            return False, self._friendly_sync_auth_error("账号登录", exc)

    def register_sync_account(self, username: str, password: str) -> tuple[bool, str]:
        clean_username = str(username or "").strip()
        clean_password = str(password or "")
        if not clean_username or not clean_password:
            return False, "请输入账号和密码"

        base_url = self._resolve_sync_base_url()
        if not base_url:
            return False, "未配置同步服务地址，请先设置 SYNC_SERVER_URL"

        timeout_raw = str(os.environ.get("SYNC_SERVER_TIMEOUT", "12")).strip()
        try:
            timeout_seconds = max(0.1, float(timeout_raw))
        except ValueError:
            timeout_seconds = 5.0

        try:
            adapter = HttpSyncBackendAdapter(base_url=base_url, timeout_seconds=timeout_seconds)
        except BaseException as exc:
            return False, self._friendly_sync_auth_error("账号注册", exc)

        try:
            adapter.register_account(username=clean_username, password=clean_password)
        except BaseException as exc:
            return False, self._friendly_sync_auth_error("账号注册", exc)

        try:
            token = adapter.login_account(username=clean_username, password=clean_password)
        except BaseException as exc:
            return False, f"账号已注册，但自动登录失败：{self._friendly_sync_auth_error('账号登录', exc)}"

        source_profile_id = str(self.repository.get_profile_id())
        source_summary = self._load_profile_summary(source_profile_id)

        switched, switch_message = self._switch_local_profile(clean_username)
        if not switched:
            return False, switch_message

        account_status = self._fetch_sync_account_status(adapter)
        self._persist_sync_account(clean_username, token, base_url, account_status)
        os.environ["SYNC_USERNAME"] = clean_username
        os.environ["SYNC_SERVER_TOKEN"] = token
        ok, message = self._activate_sync_adapter(adapter)
        if not ok:
            return False, message
        if source_profile_id != clean_username and bool(source_summary.get("has_data", False)):
            self._pending_post_login_profile_context = {
                "source_profile_id": source_profile_id,
                "target_profile_id": clean_username,
                "source_summary": source_summary,
            }
        return True, f"账号 {clean_username} 注册并登录成功，已启动同步"

    def get_sync_account_username(self) -> str:
        settings = self.repository.get_sync_account_settings()
        return str(getattr(settings, "username", "")).strip()

    def get_last_logged_out_sync_username(self) -> str:
        return str(getattr(self, "_last_logged_out_sync_username", "") or "").strip()

    def logout_sync_account(self) -> tuple[bool, str]:
        persisted = self.repository.get_sync_account_settings()
        self._last_logged_out_sync_username = str(getattr(persisted, "username", "") or "").strip()
        base_url = str(getattr(persisted, "server_url", "")).strip()

        self.repository.save_sync_account_settings(
            SyncAccountSettings(
                "",
                "",
                base_url,
                0.0,
                active_profile_id=str(self.repository.get_profile_id()),
                last_profile_id=str(self.repository.get_profile_id()),
            )
        )
        if "SYNC_SERVER_TOKEN" in os.environ:
            del os.environ["SYNC_SERVER_TOKEN"]
        if "SYNC_USERNAME" in os.environ:
            del os.environ["SYNC_USERNAME"]

        switched, switch_message = self._switch_local_profile("__guest__")
        if not switched:
            return False, switch_message

        self.repository.save_sync_account_settings(
            SyncAccountSettings(
                "",
                "",
                base_url,
                0.0,
                active_profile_id=str(self.repository.get_profile_id()),
                last_profile_id=str(self.repository.get_profile_id()),
            )
        )

        self.sync_service.adapter = self._build_sync_adapter()
        return True, "已退出登录"

    def send_sync_verification_code(self, email: str) -> tuple[bool, str]:
        clean_email = str(email or "").strip()
        if not clean_email:
            return False, "请输入邮箱地址"

        base_url = self._resolve_sync_base_url()
        try:
            adapter = HttpSyncBackendAdapter(base_url=base_url, timeout_seconds=5.0)
            adapter.send_verification_code(clean_email)
            return True, "验证码已发送"
        except BaseException as exc:
            return False, self._friendly_sync_auth_error("发送验证码", exc)

    def reset_sync_account_password(self, email: str, verify_code: str, new_password: str) -> tuple[bool, str]:
        clean_email = str(email or "").strip()
        clean_code = str(verify_code or "").strip()
        if not clean_email or not clean_code or not new_password:
            return False, "请输入邮箱、验证码和新密码"

        base_url = self._resolve_sync_base_url()
        try:
            adapter = HttpSyncBackendAdapter(base_url=base_url, timeout_seconds=5.0)
            adapter.reset_password(clean_email, clean_code, new_password)
            return True, "密码已重置，请返回登录"
        except BaseException as exc:
            return False, self._friendly_sync_auth_error("重置密码", exc)

    def change_sync_account_password(self, old_password: str, new_password: str) -> tuple[bool, str]:
        settings = self.repository.get_sync_account_settings()
        username = str(getattr(settings, "username", "") or "").strip()
        token = str(getattr(settings, "session_token", "") or "").strip()
        if not username or not token:
            return False, "请先登录后再修改密码"
        if not old_password or not new_password:
            return False, "请输入当前密码和新密码"

        base_url = self._resolve_sync_base_url()
        try:
            adapter = HttpSyncBackendAdapter(base_url=base_url, timeout_seconds=5.0, token=token)
            adapter.change_password(username, old_password, new_password)
            return True, "密码已更新"
        except BaseException as exc:
            return False, self._friendly_sync_auth_error("修改密码", exc)

    def _ensure_viewer_window(self):
        if self.viewer_window is None:
            from slicead.ui.viewer_window import ViewerWindow

            self.viewer_window = ViewerWindow(self)
            self.stacked_widget.addWidget(self.viewer_window)
            try:
                self.viewer_window.apply_theme()
            except Exception:
                pass
        return self.viewer_window

    def show_viewer(self, filepath, page_number):
        if not filepath or (not os.path.isfile(str(filepath))):
            QMessageBox.warning(
                self,
                "文件不存在",
                f"无法打开文件，文件可能已被移动或删除:\n{filepath}",
            )
            return

        viewer_window = self._ensure_viewer_window()

        if self.stacked_widget.currentWidget() is viewer_window and viewer_window.is_document_loaded:
            schedule_fn = getattr(self.bookshelf_view, "schedule_auto_sync_if_dirty", None)
            if callable(schedule_fn):
                schedule_fn("switch_book")

        # 记录访问时间与行为数据
        self.repository.mark_book_accessed(filepath)
        
        viewer_window.open_document(filepath, page_number)
        self.stacked_widget.setCurrentWidget(viewer_window)

    def show_bookshelf(self, changed_filepath: str | None = None, refresh: bool = True):
        schedule_fn = getattr(self.bookshelf_view, "schedule_auto_sync_if_dirty", None)
        if callable(schedule_fn):
            schedule_fn("leave_book")
        self.stacked_widget.setCurrentWidget(self.bookshelf_view)
        if not refresh:
            return
        if changed_filepath and hasattr(self.bookshelf_view, "refresh_book_entry"):
            try:
                if self.bookshelf_view.refresh_book_entry(changed_filepath):
                    return
            except Exception:
                pass
        self.bookshelf_view.refresh()

    def changeEvent(self, event):
        """追踪窗口最小化状态，用于阻止 Win+D 后的意外激活。"""
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._is_minimized_by_user = bool(self.isMinimized())

    def nativeEvent(self, event_type, message):
        """拦截 Windows 原生消息，阻止最小化状态下的意外激活。

        FramelessWindowHint 最大化后，Windows DWM 对 Win+D 的最小化/恢复
        行为处理异常：当用户点击其他应用时，DWM 可能错误地向 slicead 发送
        WM_ACTIVATE(WA_CLICKACTIVE) 消息，导致窗口被强制恢复到前台。
        此处检测到窗口处于最小化状态时，直接吞掉激活消息。
        """
        if sys.platform == "win32" and self._is_minimized_by_user:
            try:
                import ctypes
                from ctypes import wintypes
                # WM_ACTIVATE = 0x0006
                # LOWORD(wParam) = WA_INACTIVE(0), WA_ACTIVE(1), WA_CLICKACTIVE(2)
                msg = ctypes.cast(int(message), ctypes.POINTER(wintypes.MSG)).contents
                if msg.message == 0x0006:
                    activate_type = msg.wParam & 0xFFFF
                    if activate_type in (1, 2):  # WA_ACTIVE or WA_CLICKACTIVE
                        # 窗口处于最小化状态，拒绝意外激活
                        return True, 0
            except Exception:
                pass
        return super().nativeEvent(event_type, message)

    def closeEvent(self, event):
        self._shutdown_background_tasks(reason="closeEvent")

        event.accept()

    def _shutdown_background_tasks(self, reason: str = ""):
        # 窗口关闭或应用退出时统一处理后台任务收尾。
        if self._is_shutting_down:
            return
        self._is_shutting_down = True

        viewer_window = getattr(self, "viewer_window", None)
        if viewer_window is not None and self.stacked_widget.currentWidget() is viewer_window and viewer_window.is_document_loaded:
            viewer_window.close_document()

        if self.ocr_service.is_running():
            self.ocr_service.stop_task()

        rag_service = getattr(self, "rag_service", None)
        stop_all = getattr(rag_service, "stop_all", None)
        if callable(stop_all):
            stop_all()

        try:
            auto_sync_enabled = bool(getattr(self.repository.get_style_settings(), "auto_sync_enabled", False))
        except Exception:
            auto_sync_enabled = False

        if self.sync_service.is_sync_running():
            self.sync_service.flush_before_exit()
        elif auto_sync_enabled:
            self.sync_service.flush_before_exit()

        if False:
            reply = QMessageBox.question(
                self,
                "同步仍在进行",
                "检测到同步任务尚未结束。是否等待同步完成后再退出？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reply == QMessageBox.StandardButton.No:
                self.sync_service.syncStatusChanged.emit("用户放弃等待同步完成")
            else:
                self.sync_service.flush_before_exit()
        elif False and auto_sync_enabled:
            self.sync_service.flush_before_exit()

        if reason:
            print(f"[Thread] MainWindow shutdown-complete reason={reason}")

        self._is_shutting_down = False

    def reload_theme(self):
        """
        重新加载并应用全局主题设置。
        调色板变化 → 全量刷新（含子视图 apply_theme）。
        仅夜间模式变化 → 追加文字色覆盖规则（轻量，不重建 QSS）。
        """
        from PySide6.QtWidgets import QApplication
        from slicead.ui.styles.theme_manager import ThemeEngine

        s = self.repository.get_style_settings()
        palette = ThemeEngine.resolve_palette(s)

        # 同步夜间模式 opacity 到 QApplication property（在生成 QSS 前）
        night_enabled = bool(getattr(s, "reader_night_mode_enabled", False))
        night_opacity = float(getattr(s, "pdf_night_mode_opacity", 0.45)) if night_enabled else 0.0
        ThemeEngine.set_night_mode_opacity(night_opacity)

        # 基础调色板签名（不含夜间模式）
        base_sig = "|".join([
            palette.name, palette.bg_primary, palette.bg_secondary,
            palette.bg_tertiary, palette.text_primary, palette.text_secondary,
            palette.accent, palette.accent_hover, palette.border, palette.selection,
        ])
        palette_changed = (base_sig != getattr(self, "_last_base_palette_sig", ""))

        app_instance = QApplication.instance()
        if isinstance(app_instance, QApplication):
            ThemeEngine.set_runtime_accent_color(app_instance, palette.accent)
            surface_tokens = ThemeEngine._derive_surface_tokens(palette)
            ThemeEngine.set_runtime_combobox_drop_colors(
                app_instance,
                surface_tokens["surface_2"],
                surface_tokens["card"],
                ThemeEngine._adjust_toward(surface_tokens["surface_2"], palette.bg_primary, 0.24),
            )

            if palette_changed:
                # 调色板变了 → 全量重建 QSS
                self._last_base_palette_sig = base_sig
                ThemeEngine._STYLESHEET_CACHE.clear()
                # [Fix] 生成不含夜间模式的基础 QSS（夜间文字色由 overlay 追加），
                # 避免 _cached_base_qss 中固化夜间颜色导致后续切换时重复变暗。
                ThemeEngine.set_night_mode_opacity(0.0)
                base_qss = ThemeEngine.generate_stylesheet(palette)
                ThemeEngine.set_night_mode_opacity(night_opacity)
                self._cached_base_qss = base_qss
                night_qss = ThemeEngine.build_night_text_overlay()
                app_instance.setStyleSheet(base_qss + "\n" + night_qss)
                if hasattr(self, 'bookshelf_view'):
                    self.bookshelf_view.apply_theme()
                vw = self.viewer_window  # type: ignore[union-attr]
                if vw is not None:
                    vw.apply_theme()
            else:
                # 仅夜间模式变化 → 只替换文字色覆盖层（极轻量）
                base_qss = getattr(self, "_cached_base_qss", "")
                if not base_qss:
                    ThemeEngine._STYLESHEET_CACHE.clear()
                    # [Fix] 基础 QSS 不应包含夜间变暗，避免重复变暗
                    ThemeEngine.set_night_mode_opacity(0.0)
                    base_qss = ThemeEngine.generate_stylesheet(palette)
                    ThemeEngine.set_night_mode_opacity(night_opacity)
                    self._cached_base_qss = base_qss
                night_qss = ThemeEngine.build_night_text_overlay()
                app_instance.setStyleSheet(base_qss + "\n" + night_qss)
                vw = self.viewer_window  # type: ignore[union-attr]
                if vw is not None:
                    vw._apply_pdf_night_mode()
                    vw._apply_epub_reading_style()
                    vw._refresh_chat_panel_theme()

            ThemeEngine.install_combobox_arrow_style(app_instance)

    def restart_application(self) -> bool:
        app_instance = QApplication.instance()
        if not isinstance(app_instance, QApplication):
            return False

        arguments = list(app_instance.arguments() or [])
        executable = Path(sys.executable)
        launch_args = arguments[1:] if len(arguments) > 1 else []
        if not bool(getattr(sys, "frozen", False)):
            script_path = Path(sys.argv[0] if sys.argv else "").resolve()
            if script_path.exists():
                launch_args = [str(script_path), *launch_args]
            if os.name == "nt" and executable.name.lower() == "python.exe":
                pythonw = executable.with_name("pythonw.exe")
                if pythonw.exists():
                    executable = pythonw
        started = QProcess.startDetached(str(executable), launch_args, os.getcwd())
        if started:
            app_instance.quit()
        return bool(started)

    def apply_shortcuts(self):
        """全局快捷键：作用于整个主窗口（含子控件）。"""
        s = None
        try:
            s = self.repository.get_style_settings()
        except Exception:
            pass

        shortcuts = {}
        if s and hasattr(s, "shortcuts") and isinstance(s.shortcuts, dict):
            shortcuts = s.shortcuts

        def get_list(key: str, fallback: list[str]):
            v = shortcuts.get(key, fallback)
            if isinstance(v, str):
                v = [v]
            if not isinstance(v, list):
                return fallback
            return [str(x).strip() for x in v if str(x).strip()]

        if hasattr(self, "_shortcuts"):
            for sc in self._shortcuts:
                try:
                    sc.setEnabled(False)
                    sc.deleteLater()
                except Exception:
                    pass
        self._shortcuts = []

        def bind(key: str, fallback: list[str], handler):
            for seq in get_list(key, fallback):
                try:
                    sc = QShortcut(QKeySequence(seq), self)
                    sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
                    sc.activated.connect(handler)
                    self._shortcuts.append(sc)
                except Exception:
                    pass

        def open_settings():
            current = self.stacked_widget.currentWidget()
            if current is self.bookshelf_view:
                self.bookshelf_view.open_settings()
            elif self.viewer_window is not None and current is self.viewer_window:
                self.viewer_window.open_settings()
            else:
                # fallback
                self.bookshelf_view.open_settings()

        def import_books():
            # 导入比较像书架动作：先回书架再打开文件选择
            self.show_bookshelf()
            self.bookshelf_view.open_new_book()

        def focus_search():
            current = self.stacked_widget.currentWidget()
            if self.viewer_window is not None and current is self.viewer_window:
                self.viewer_window.focus_search()
            else:
                self.show_bookshelf()
                self.bookshelf_view.focus_search()

        bind("global.open_settings", ["Ctrl+,"], open_settings)
        bind("global.import_books", ["Ctrl+O"], import_books)
        bind("global.focus_search", ["Ctrl+F"], focus_search)
        bind("global.go_bookshelf", ["Ctrl+B"], self.show_bookshelf)

