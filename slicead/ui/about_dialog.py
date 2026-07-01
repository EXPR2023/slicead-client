from __future__ import annotations

import json
import hashlib
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from slicead.application.utils.app_info import get_app_version_info, is_newer_version
from slicead.application.utils.incremental_update import select_incremental_patch
from slicead.ui.i18n import apply_i18n_to_widget


class _UpdateCheckSignals(QObject):
    finished = Signal(bool, dict, str)


class _UpdateCheckWorker(QRunnable):
    def __init__(self, manifest_url: str, current_version: str, variant: str, timeout_seconds: float = 12.0):
        super().__init__()
        self.manifest_url = str(manifest_url or "").strip()
        self.current_version = str(current_version or "").strip()
        self.variant = str(variant or "").strip()
        self.timeout_seconds = float(timeout_seconds)
        self.signals = _UpdateCheckSignals()

    def run(self) -> None:
        if not self.manifest_url:
            self.signals.finished.emit(False, {}, "未配置更新检查地址。")
            return

        query = urllib.parse.urlencode(
            {
                "current_version": self.current_version,
                "variant": self.variant,
            }
        )
        separator = "&" if "?" in self.manifest_url else "?"
        url = self.manifest_url + separator + query
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "SliceadUpdater/1.0"})
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as response:
                raw = response.read(1024 * 1024)
            data = json.loads(raw.decode("utf-8", "replace"))
            if not isinstance(data, dict):
                raise RuntimeError("更新服务返回格式不正确。")
            latest = str(data.get("latest_version", "") or "").strip()
            if "update_available" not in data:
                data["update_available"] = is_newer_version(latest, self.current_version)
            self.signals.finished.emit(True, data, "")
        except urllib.error.URLError as exc:
            self.signals.finished.emit(False, {}, f"无法连接更新服务：{exc.reason}")
        except Exception as exc:
            self.signals.finished.emit(False, {}, f"检查更新失败：{exc}")


class _InstallerDownloadSignals(QObject):
    progress = Signal(int)
    finished = Signal(bool, str, str)


class _InstallerDownloadWorker(QRunnable):
    def __init__(self, installer_url: str, timeout_seconds: float = 30.0):
        super().__init__()
        self.installer_url = str(installer_url or "").strip()
        self.timeout_seconds = float(timeout_seconds)
        self.signals = _InstallerDownloadSignals()

    def run(self) -> None:
        if not self.installer_url:
            self.signals.finished.emit(False, "", "未找到安装包下载地址。")
            return

        try:
            parsed = urllib.parse.urlparse(self.installer_url)
            suffix = Path(parsed.path).suffix or ".exe"
            target_dir = Path(tempfile.gettempdir()) / "SliceadUpdates"
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / f"Slicead-update-{int(time.time())}{suffix}"

            req = urllib.request.Request(self.installer_url, headers={"User-Agent": "SliceadUpdater/1.0"})
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as response:
                total = int(response.headers.get("Content-Length", "0") or 0)
                downloaded = 0
                with target.open("wb") as handle:
                    while True:
                        chunk = response.read(1024 * 256)
                        if not chunk:
                            break
                        handle.write(chunk)
                        downloaded += len(chunk)
                        if total > 0:
                            self.signals.progress.emit(max(0, min(100, int(downloaded * 100 / total))))
            self.signals.progress.emit(100)
            self.signals.finished.emit(True, str(target), "")
        except Exception as exc:
            self.signals.finished.emit(False, "", f"下载安装包失败：{exc}")


class _PatchDownloadWorker(QRunnable):
    def __init__(self, patch: dict[str, Any], manifest_url: str, target_version: str, timeout_seconds: float = 30.0):
        super().__init__()
        self.patch = dict(patch or {})
        self.manifest_url = str(manifest_url or "").strip()
        self.target_version = str(target_version or "").strip()
        self.timeout_seconds = float(timeout_seconds)
        self.signals = _InstallerDownloadSignals()

    def _assert_allowed_url(self, url: str) -> None:
        parsed = urllib.parse.urlparse(url)
        manifest = urllib.parse.urlparse(self.manifest_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise RuntimeError("增量包地址无效。")
        if manifest.netloc and parsed.netloc.lower() != manifest.netloc.lower():
            raise RuntimeError("增量包地址与更新服务不一致。")

    def run(self) -> None:
        patch_url = str(self.patch.get("patch_url", "") or "").strip()
        expected_sha = str(self.patch.get("sha256", "") or "").strip().lower()
        expected_size = int(self.patch.get("size", 0) or 0)
        if not patch_url or not expected_sha or expected_size <= 0:
            self.signals.finished.emit(False, "", "增量更新信息不完整。")
            return
        try:
            self._assert_allowed_url(patch_url)
            target_dir = Path(tempfile.gettempdir()) / "SliceadUpdates" / (self.target_version or str(int(time.time())))
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / "patch.zip"
            req = urllib.request.Request(patch_url, headers={"User-Agent": "SliceadUpdater/1.0"})
            hasher = hashlib.sha256()
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as response:
                total = int(response.headers.get("Content-Length", "0") or 0) or expected_size
                downloaded = 0
                with target.open("wb") as handle:
                    while True:
                        chunk = response.read(1024 * 256)
                        if not chunk:
                            break
                        handle.write(chunk)
                        hasher.update(chunk)
                        downloaded += len(chunk)
                        if total > 0:
                            self.signals.progress.emit(max(0, min(100, int(downloaded * 100 / total))))
            if target.stat().st_size != expected_size:
                raise RuntimeError("增量包大小校验失败。")
            if hasher.hexdigest().lower() != expected_sha:
                raise RuntimeError("增量包 SHA256 校验失败。")
            self.signals.progress.emit(100)
            self.signals.finished.emit(True, str(target), "")
        except Exception as exc:
            self.signals.finished.emit(False, "", f"下载增量包失败：{exc}")


class AboutSliceadDialog(QDialog):
    def __init__(self, app_controller: Any, parent=None):
        super().__init__(parent)
        self.app = app_controller
        self._pool = QThreadPool.globalInstance()
        self._latest_manifest: dict[str, Any] = {}
        self._installer_path = ""
        self._last_manifest_url = ""

        self.setWindowTitle("关于 Slicead")
        self.setModal(True)
        self.setMinimumWidth(460)

        info_getter = getattr(self.app, "get_app_version_info", None)
        raw_version_info = info_getter() if callable(info_getter) else get_app_version_info()
        self.version_info = raw_version_info if isinstance(raw_version_info, dict) else {}
        self.current_version = str(self.version_info.get("version", "") or "").strip()
        self.current_variant = str(self.version_info.get("variant", "") or "").strip()

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 20)
        root.setSpacing(14)

        card = QFrame(self)
        card.setObjectName("aboutCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(18, 16, 18, 16)
        card_layout.setSpacing(10)
        root.addWidget(card)

        title = QLabel("Slicead", card)
        title.setObjectName("aboutTitle")
        self._make_label_transparent(title)
        card_layout.addWidget(title)

        version = QLabel(f"版本：{self.current_version}    构建：{self.current_variant}", self)
        version.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        card_layout.addWidget(version)

        copyright_label = QLabel(
            f"{self.version_info.get('copyright', '')}\n许可证：{self.version_info.get('license', '')}",
            self,
        )
        copyright_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        card_layout.addWidget(copyright_label)

        links = QLabel(self._build_links_html(), self)
        links.setOpenExternalLinks(True)
        links.setTextFormat(Qt.TextFormat.RichText)
        links.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        card_layout.addWidget(links)

        self.lbl_status = QLabel("可在这里检查并安装 Slicead 新版本。", self)
        self.lbl_status.setWordWrap(True)
        root.addWidget(self.lbl_status)
        for label in self.findChildren(QLabel):
            self._make_label_transparent(label)

        self.progress = QProgressBar(self)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.hide()
        root.addWidget(self.progress)

        action_row = QHBoxLayout()
        action_row.addStretch(1)
        self.btn_check = QPushButton("检查更新", self)
        self.btn_install = QPushButton("下载并安装", self)
        self.btn_install.setEnabled(False)
        self.btn_close = QPushButton("关闭", self)
        action_row.addWidget(self.btn_check)
        action_row.addWidget(self.btn_install)
        action_row.addWidget(self.btn_close)
        root.addLayout(action_row)

        self.btn_check.clicked.connect(self.check_for_updates)
        self.btn_install.clicked.connect(self.download_and_install)
        self.btn_close.clicked.connect(self.accept)

        self._apply_style()
        apply_i18n_to_widget(self, getattr(self.app, "repository", None))

    def _call_app(self, name: str, fallback: str = "") -> str:
        method = getattr(self.app, name, None)
        if callable(method):
            try:
                return str(method() or "").strip()
            except Exception:
                return fallback
        return fallback

    def _build_links_html(self) -> str:
        terms_url = self._call_app("get_terms_url", "https://slicead.net/terms")
        copyright_url = self._call_app("get_copyright_url", "https://slicead.net/copyright")
        download_url = self._call_app("get_download_page_url", "https://slicead.net/download")
        return (
            f'<a href="{terms_url}">服务条款</a>'
            f' &nbsp;·&nbsp; <a href="{copyright_url}">版权信息</a>'
            f' &nbsp;·&nbsp; <a href="{download_url}">下载页面</a>'
        )

    def _make_label_transparent(self, label: QLabel) -> None:
        label.setAutoFillBackground(False)
        label.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def _apply_i18n(self, widget=None) -> None:
        apply_i18n_to_widget(widget or self, getattr(self.app, "repository", None))

    def _set_status_text(self, text: str) -> None:
        self.lbl_status.setText(str(text or ""))
        self._apply_i18n(self.lbl_status)

    def check_for_updates(self) -> None:
        manifest_url = self._call_app("get_update_manifest_url", "")
        self._last_manifest_url = manifest_url
        self.btn_check.setEnabled(False)
        self.btn_install.setEnabled(False)
        self._set_status_text("正在检查更新...")
        worker = _UpdateCheckWorker(manifest_url, self.current_version, self.current_variant)
        worker.signals.finished.connect(self._on_update_check_finished)
        self._pool.start(worker)

    def _on_update_check_finished(self, ok: bool, data: dict, message: str) -> None:
        self.btn_check.setEnabled(True)
        if not ok:
            self._set_status_text(message or "检查更新失败。")
            return

        self._latest_manifest = dict(data)
        latest = str(data.get("latest_version", "") or "").strip()
        notes = str(data.get("release_notes", "") or "").strip()
        if bool(data.get("update_available", False)):
            self.btn_install.setEnabled(True)
            suffix = f"\n{notes}" if notes else ""
            if bool(data.get("incremental_available", False)) and self.current_variant.upper() == "C":
                self._set_status_text(f"发现新版本 {latest}，可使用增量更新安装。{suffix}")
                return
            self._set_status_text(f"发现新版本 {latest}，可下载并安装。{suffix}")
            return

        self._set_status_text(f"当前已是最新版本（{self.current_version}）。")

    def download_and_install(self) -> None:
        patch = select_incremental_patch(self._latest_manifest, self.current_version, self.current_variant)
        if patch:
            self._download_and_install_patch(patch)
            return
        installer_url = str(self._latest_manifest.get("installer_url", "") or "").strip()
        if not installer_url:
            self._set_status_text("更新信息里没有安装包地址，请打开下载页面手动获取。")
            return

        reply = QMessageBox.question(
            self,
            "安装更新",
            "将下载最新安装包并启动安装程序。请先保存正在编辑的内容。是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self.progress.setValue(0)
        self.progress.show()
        self.btn_check.setEnabled(False)
        self.btn_install.setEnabled(False)
        self._set_status_text("正在下载安装包...")
        worker = _InstallerDownloadWorker(installer_url)
        worker.signals.progress.connect(self.progress.setValue)
        worker.signals.finished.connect(self._on_installer_download_finished)
        self._pool.start(worker)

    def _download_and_install_patch(self, patch: dict[str, Any]) -> None:
        target_version = str(self._latest_manifest.get("target_version") or self._latest_manifest.get("latest_version") or "").strip()
        reply = QMessageBox.question(
            self,
            "安装增量更新",
            "将下载增量更新包并关闭 Slicead 完成替换。请先保存正在编辑的内容。是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.progress.setValue(0)
        self.progress.show()
        self.btn_check.setEnabled(False)
        self.btn_install.setEnabled(False)
        self._set_status_text("正在下载增量更新包...")
        worker = _PatchDownloadWorker(patch, self._last_manifest_url, target_version)
        worker.signals.progress.connect(self.progress.setValue)
        worker.signals.finished.connect(lambda ok, path, message: self._on_patch_download_finished(ok, path, message, target_version))
        self._pool.start(worker)

    def _on_patch_download_finished(self, ok: bool, path: str, message: str, target_version: str) -> None:
        self.btn_check.setEnabled(True)
        self.btn_install.setEnabled(True)
        if not ok:
            self._latest_manifest["incremental_available"] = False
            self._set_status_text((message or "增量更新下载失败。") + "\n可改用完整安装包更新。")
            return
        launcher = getattr(self.app, "launch_incremental_updater", None)
        launched = bool(launcher(path, target_version)) if callable(launcher) else False
        if launched:
            self._set_status_text("增量更新器已启动，Slicead 将关闭并完成更新。")
            return
        self._latest_manifest["incremental_available"] = False
        self._set_status_text("增量更新器启动失败，可改用完整安装包更新。")

    def _on_installer_download_finished(self, ok: bool, path: str, message: str) -> None:
        self.btn_check.setEnabled(True)
        self.btn_install.setEnabled(True)
        if not ok:
            self._set_status_text(message or "下载安装包失败。")
            return

        launcher = getattr(self.app, "launch_installer", None)
        launched = bool(launcher(path)) if callable(launcher) else False
        if launched:
            self._set_status_text("安装程序已启动。请按安装向导完成更新。")
            return
        self._set_status_text("安装包已下载，但无法自动启动。请从下载页面手动安装。")

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            QDialog {
                background: #101624;
                color: #e8ecff;
            }
            QFrame#aboutCard {
                background: #151d2f;
                border: 1px solid #2b3652;
                border-radius: 8px;
            }
            QLabel#aboutTitle {
                font-size: 22px;
                font-weight: 700;
                background: transparent;
            }
            QLabel {
                color: #dfe4ff;
                background: transparent;
                border: none;
            }
            QLabel a {
                color: #8fb3ff;
            }
            QPushButton {
                padding: 7px 14px;
                border-radius: 6px;
                background: #253250;
                color: #eef3ff;
                border: 1px solid #3b4a70;
            }
            QPushButton:hover {
                background: #304064;
            }
            QPushButton:disabled {
                color: #808aa4;
                background: #1b2335;
            }
            QProgressBar {
                border: 1px solid #34415f;
                border-radius: 5px;
                text-align: center;
            }
            QProgressBar::chunk {
                background: #699cff;
                border-radius: 5px;
            }
            """
        )
