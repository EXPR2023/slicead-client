from typing import Optional
import os

from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QTreeWidget,
                               QTreeWidgetItem, QPushButton, QHeaderView,
                               QMessageBox, QLabel, QCheckBox,
                               QLineEdit, QFileDialog)
from PySide6.QtCore import Qt
from PySide6.QtGui import QFontMetrics, QIntValidator
from slicead.application.utils.capability_messages import format_hint_message
from slicead.application.toc.toc_worker import AiTocOcrWorker, TocLlmPlannerWorker
from slicead.data.library_repository import LibraryRepository
from slicead.domain.models import OcrSettings
from slicead.infrastructure.pdf_service import PdfService
from slicead.app import debug
from slicead.app.thread_lifecycle import log_thread_event, stop_qthread


class TOCEditorDialog(QDialog):
    def __init__(
        self,
        parent,
        toc_candidates,
        filepath=None,
        page_range=None,
        llm_service=None,
        ocr_settings: OcrSettings | None = None,
        repository: Optional[LibraryRepository] = None,
        capability_service=None,
    ):
        super().__init__(parent)
        self.setWindowTitle("目录结构编辑器")
        self.resize(600, 500)
        self.final_toc = None
        self.filepath = filepath
        self.repository = repository
        self._pdf_service = PdfService()
        self._page_number_standard = "physical"
        self._logical_start_physical = 1
        self._page_count = 0
        self._refresh_page_number_profile()

        # 确保对话框/树使用有效的字号，避免 Qt 在某些缩放场景下出现 pixelSize=-1 警告
        base_font = self.font()
        if base_font.pixelSize() is not None and base_font.pixelSize() <= 0:
            base_font.setPixelSize(14)
        elif base_font.pointSize() <= 0:
            base_font.setPointSize(10)
        self.setFont(base_font)

        stored_page_range = None
        if repository and filepath:
            try:
                stored_page_range = repository.get_toc_page_range(filepath)
            except Exception:
                stored_page_range = None

        provided_range = str(page_range).strip() if page_range else ""
        self.page_range = provided_range or stored_page_range or "1-10"
        self.llm_service = llm_service
        self.capability_service = capability_service
        self._toc_worker = None
        self._ai_worker = None
        self._toc_correction_review = None
        self.ocr_settings = ocr_settings or OcrSettings()
        self._changing_pages = False
        self._current_editing_item = None
        self._last_page_cache = {}
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowCloseButtonHint | Qt.WindowType.WindowSystemMenuHint)
        self.setWindowFlag(Qt.WindowType.WindowMinimizeButtonHint, False)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, False)
        self._busy = False
        self._debug_toc = str(os.environ.get("SLICEAD_DEBUG_TOC", "")).lower() in {"1", "true", "yes", "on"}

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(12, 10, 12, 12)

        content = QVBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)

        # 说明
        content.addWidget(QLabel("请核对并调整目录结构。完成后点击“应用”写入 PDF。"))

        # 页码范围与初步识别控制
        range_layout = QHBoxLayout()
        range_layout.addWidget(QLabel("目录页范围"))
        self.page_range_input = QLineEdit(self.page_range)
        self.page_range_input.setPlaceholderText("例如: 1-5, 7")
        range_layout.addWidget(self.page_range_input)

        self.btn_extract = QPushButton("📑 智能提取目录")
        self.btn_extract.setToolTip("让 LLM 像对话窗口一样自主规划并调用可用工具，生成目录草稿供预览")
        self.btn_extract.clicked.connect(self.on_extract)
        range_layout.addWidget(self.btn_extract)

        self.lbl_extract_status = QLabel("")
        self.lbl_extract_status.setFixedWidth(190)
        self.lbl_extract_status.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.lbl_extract_status.setStyleSheet("color: #8a919f; font-size: 9pt;")
        range_layout.addWidget(self.lbl_extract_status)
        content.addLayout(range_layout)

        # 目录树
        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels(["章节标题", "对应页码"])
        self._update_page_column_header()
        # 同步字体以避免编辑器与树字号不一致导致的 Qt 警告
        self.tree.setFont(base_font)
        self.tree.setStyleSheet("QTreeWidget{font-size:12px;} QTreeWidget::item{font-size:12px;}")
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.setIndentation(18)
        self.tree.setItemsExpandable(True)
        self.tree.setAnimated(True)
        self.tree.setColumnWidth(1, 90)
        self.tree.setExpandsOnDoubleClick(True)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)

        self.tree.itemChanged.connect(self.on_tree_item_changed)
        self.tree.itemSelectionChanged.connect(self._on_selection_changed)

        content.addWidget(self.tree)

        # 工具栏
        btn_layout = QHBoxLayout()

        btn_add = QPushButton("➕ 添加条目")
        btn_add.clicked.connect(self.add_row)
        btn_delete = QPushButton("➖ 删除选中")
        btn_delete.clicked.connect(self.delete_row)

        btn_import = QPushButton("📥 导入JSON")
        btn_import.clicked.connect(self.import_json)
        btn_export = QPushButton("📤 导出JSON")
        btn_export.clicked.connect(self.export_json)

        btn_layout.addWidget(btn_add)
        btn_layout.addWidget(btn_delete)
        btn_layout.addWidget(btn_import)
        btn_layout.addWidget(btn_export)
        btn_layout.addStretch()


        content.addLayout(btn_layout)

        # [新增] 联动调整选项栏
        option_layout = QHBoxLayout()
        self.chk_auto_shift = QCheckBox("联动调整后续页码 (顺次后延)")
        self.chk_auto_shift.setChecked(True)  # 默认开启
        self.chk_auto_shift.setToolTip("开启后，修改某一页的页码，其下方所有章节页码会同步增加/减少相同数值。")
        option_layout.addWidget(self.chk_auto_shift)
        self.btn_collapse_all = QPushButton("⤵ 全部折叠")
        self.btn_collapse_all.clicked.connect(self.tree.collapseAll)
        option_layout.addWidget(self.btn_collapse_all)
        option_layout.addStretch()
        self.lbl_ai_status = QLabel("")
        self.lbl_ai_status.setStyleSheet("color: #8a919f; font-size: 9pt;")
        option_layout.addWidget(self.lbl_ai_status)
        content.addLayout(option_layout)

        # 填充数据（放在联动控件初始化之后，避免 itemChanged 提前访问未就绪属性）
        self._populate_tree(toc_candidates)

        # 底部按钮
        bottom_layout = QHBoxLayout()
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)

        btn_apply = QPushButton("应用到文档")
        # [Fix] 必须同时设置 font-size，防止 Qt 把 point size 重置为 -1
        btn_apply.setStyleSheet("background-color: #4f86f7; color: white; font-size: 10pt; font-weight: bold;")
        btn_apply.clicked.connect(self.on_apply)
        self.btn_apply = btn_apply

        bottom_layout.addStretch()
        bottom_layout.addWidget(btn_cancel)
        bottom_layout.addWidget(btn_apply)
        content.addLayout(bottom_layout)

        main_layout.addLayout(content)

    def _refresh_page_number_profile(self):
        self._page_number_standard = "physical"

        self._page_count = 0
        if self.filepath:
            try:
                self._page_count = int(self._pdf_service.get_page_count(self.filepath) or 0)
            except Exception:
                self._page_count = 0

        self._logical_start_physical = 1

    def _update_page_column_header(self):
        if not hasattr(self, "tree"):
            return
        label = "对应页码（实际页）"
        tip = "当前按书籍实际页显示（首页=1）。"
        self.tree.headerItem().setText(1, label)
        self.tree.setToolTip(tip)

    def _parse_page_value(self, text: str) -> int | None:
        value = str(text or "").strip()
        if not value:
            return None
        try:
            return int(value)
        except Exception:
            return None

    def _physical_page_to_display(self, physical_page: int) -> int:
        return int(physical_page)

    def _display_page_to_physical(self, display_page: int) -> int:
        return int(display_page)

    def _set_extract_status(self, text: str, tooltip: str | None = None):
        full_text = str(text or "")
        available_width = max(24, int(self.lbl_extract_status.width() or 190) - 6)
        display_text = QFontMetrics(self.lbl_extract_status.font()).elidedText(
            full_text,
            Qt.TextElideMode.ElideRight,
            available_width,
        )
        self.lbl_extract_status.setText(display_text)
        tooltip_text = str(tooltip) if tooltip is not None else full_text
        self.lbl_extract_status.setToolTip(tooltip_text if tooltip_text != display_text else "")

    def on_extract(self):
        if not self.filepath:
            QMessageBox.warning(self, "提示", "未找到当前文件路径。")
            return

        if (self._toc_worker and self._toc_worker.isRunning()) or (self._ai_worker and self._ai_worker.isRunning()):
            QMessageBox.information(self, "提示", "提取任务正在进行中，请稍候。")
            return

        page_range_str = self.page_range_input.text().strip()
        if not page_range_str:
            QMessageBox.warning(self, "提示", "请输入有效的目录页范围。")
            return

        self._busy = True
        self.btn_extract.setEnabled(False)
        self.tree.clear()
        self._toc_correction_review = None
        self.lbl_extract_status.setToolTip("")
        
        self._set_extract_status("正在让 LLM 自主规划目录识别...")
        self._toc_worker = TocLlmPlannerWorker(
            self.filepath,
            page_range_str,
            ocr_settings=self.ocr_settings,
            llm_service=self.llm_service,
        )
        self._toc_worker.setObjectName("toc-llm-planner")
        self._toc_worker.setParent(self)
        log_thread_event(self, "create", self._toc_worker, name="toc-llm-planner")
        self._toc_worker.finished.connect(self._on_toc_toolchain_finished)
        self._toc_worker.error.connect(self._on_toc_toolchain_error)
        self._toc_worker.progress.connect(self._on_toc_toolchain_progress)
        self._toc_worker.correction_review.connect(self._on_toc_correction_review)
        self._toc_worker.start()
        log_thread_event(self, "start", self._toc_worker, name="toc-llm-planner")

    def on_ai_ocr(self):
        if not self.filepath:
            QMessageBox.warning(self, "提示", "未找到当前文件路径。")
            return

        if (self._toc_worker and self._toc_worker.isRunning()) or (self._ai_worker and self._ai_worker.isRunning()):
            QMessageBox.information(self, "提示", "提取任务正在进行中，请稍候。")
            return

        page_range_str = self.page_range_input.text().strip()
        if not page_range_str:
            QMessageBox.warning(self, "提示", "请输入有效的目录页范围。")
            return

        capability_service = getattr(self, "capability_service", None)
        if capability_service is not None:
            mode = getattr(self.ocr_settings, "mode", "cpu")
            vision_capable = False
            is_vision_capable = getattr(self.llm_service, "is_vision_capable", None)
            if callable(is_vision_capable):
                try:
                    vision_capable = bool(is_vision_capable())
                except Exception:
                    vision_capable = False
            validate = getattr(capability_service, "validate_ai_toc_request", None)
            issue = validate(mode, vision_capable) if callable(validate) else None
            if issue is not None:
                QMessageBox.warning(self, str(getattr(issue, "title", "")), format_hint_message(issue))  # pyright: ignore[reportArgumentType]
                return

        self._busy = True
        self.btn_extract.setEnabled(False)
        self.tree.clear()
        self._toc_correction_review = None
        self.lbl_extract_status.setToolTip("")
        self._set_extract_status("正在执行 AI/OCR 目录识别...")
        self._ai_worker = AiTocOcrWorker(
            self.filepath,
            page_range_str,
            self.llm_service,
            ocr_settings=self.ocr_settings,
        )
        self._ai_worker.setObjectName("toc-ai-ocr")
        self._ai_worker.setParent(self)
        log_thread_event(self, "create", self._ai_worker, name="toc-ai-ocr")
        self._ai_worker.finished.connect(self._on_toc_toolchain_finished)
        self._ai_worker.error.connect(self._on_toc_toolchain_error)
        self._ai_worker.progress.connect(self._on_toc_toolchain_progress)
        self._ai_worker.start()
        log_thread_event(self, "start", self._ai_worker, name="toc-ai-ocr")

    def _on_toc_toolchain_finished(self, candidates: list):
        self.btn_extract.setEnabled(True)
        self._busy = False
        self.btn_apply.setEnabled(True)
        self._toc_worker = None
        self._ai_worker = None
        if not candidates:
            # 明确区分没有异常但结果为空的情况
            self._set_extract_status("提取完成")
            QMessageBox.information(self, "提示", "提取已完成，但 LLM 工具调用与本地兜底解析都没有生成可用目录草稿。可以调整目录页范围，或确认所选页确实包含目录后重试。")
            return
        self._populate_tree(candidates)
        review_text = self._format_toc_correction_review(self._toc_correction_review)
        self._set_extract_status(
            f"提取完成：{review_text}" if review_text else "提取完成",
            tooltip=self._format_toc_correction_tooltip(self._toc_correction_review) or None,
        )

    def _on_toc_toolchain_error(self, err_msg: str):
        self.btn_extract.setEnabled(True)
        self._set_extract_status("提取失败", tooltip=str(err_msg or ""))
        self._busy = False
        self.btn_apply.setEnabled(True)
        self._toc_worker = None
        self._ai_worker = None
        QMessageBox.warning(self, "提取中止", err_msg)

    def _on_toc_toolchain_progress(self, msg: str):
        self._set_extract_status(msg)

    def _on_toc_correction_review(self, review: dict):
        self._toc_correction_review = dict(review) if isinstance(review, dict) else None
        review_text = self._format_toc_correction_review(self._toc_correction_review)
        if review_text:
            self._set_extract_status(
                f"LLM 校正评价：{review_text}",
                tooltip=self._format_toc_correction_tooltip(self._toc_correction_review) or None,
            )

    def _format_toc_correction_review(self, review: dict | None) -> str:
        if not isinstance(review, dict):
            return ""
        summary = str(review.get("summary", "") or "").strip()
        try:
            changed_count = int(review.get("changed_count", 0) or 0)
        except Exception:
            changed_count = 0
        confidence = review.get("confidence")
        parts = []
        if summary:
            parts.append(summary)
        if changed_count > 0:
            parts.append(f"修改 {changed_count} 处")
        try:
            confidence_value = float(confidence or 0.0)  # pyright: ignore[reportArgumentType]
        except Exception:
            confidence_value = None
        if confidence_value is not None and confidence_value > 0:
            parts.append(f"置信度 {confidence_value:.2f}")
        return "；".join(parts)

    def _format_toc_correction_tooltip(self, review: dict | None) -> str:
        if not isinstance(review, dict):
            return ""
        lines = []
        summary = str(review.get("summary", "") or "").strip()
        if summary:
            lines.append(summary)
        issues = review.get("issues", [])
        if isinstance(issues, list) and issues:
            lines.append("问题：" + "；".join(str(item).strip() for item in issues[:5] if str(item).strip()))
        warnings = review.get("warnings", [])
        if isinstance(warnings, list) and warnings:
            lines.append("警告：" + "；".join(str(item).strip() for item in warnings[:5] if str(item).strip()))
        changes = review.get("changes", [])
        if isinstance(changes, list) and changes:
            lines.append("修改：")
            for item in changes[:8]:
                if not isinstance(item, dict):
                    continue
                change_type = str(item.get("type", "") or "").strip()
                reason = str(item.get("reason", "") or "").strip()
                lines.append(f"- {change_type}: {reason}" if reason else f"- {change_type}")
        return "\n".join(line for line in lines if line)

    def _stop_workers(self):
        for label, worker in (("toc-llm-planner", self._toc_worker), ("toc-ai-ocr", self._ai_worker)):
            if worker is None:
                continue
            request_stop = None
            if hasattr(worker, "cancel"):
                request_stop = worker.cancel
            stop_qthread(
                self,
                worker,
                name=label,
                request_stop=request_stop,
                wait_ms=8000,
                terminate_wait_ms=2000,
                allow_terminate=True,
            )
        self._toc_worker = None
        self._ai_worker = None
        self._busy = False
        self.btn_apply.setEnabled(True)

    def on_tree_item_changed(self, item, column):
        if column != 1:
            return
        if self._changing_pages:
            # 程序化联动更新时也要刷新旧值缓存，避免后续 delta 计算失真。
            new_str = item.text(1)
            item.setData(1, Qt.ItemDataRole.UserRole + 1, new_str)
            self._last_page_cache[id(item)] = new_str
            return
        self._current_editing_item = item
        old_str = item.data(1, Qt.ItemDataRole.UserRole + 1)
        if old_str in (None, ""):
            old_str = self._last_page_cache.get(id(item))
        new_str = item.text(1)
        self._diag(f"itemChanged title={item.text(0)} old={old_str} new={new_str} col={column}")
        self.on_page_number_changed(item, old_str, new_str)
        # 更新缓存，避免重复计算
        item.setData(1, Qt.ItemDataRole.UserRole + 1, new_str)
        self._last_page_cache[id(item)] = new_str

    def _on_selection_changed(self):
        items = self.tree.selectedItems()
        names = [f"{it.text(0)}|{it.text(1)}" for it in items]
        self._diag(f"selection_changed count={len(items)} items={names}")
        for it in items:
            page_text = it.text(1)
            it.setData(1, Qt.ItemDataRole.UserRole + 1, page_text)
            self._last_page_cache[id(it)] = page_text

    def closeEvent(self, event):
        if self._busy:
            reply = QMessageBox.question(
                self,
                "确认关闭",
                "目录识别仍在进行，是否中止并关闭窗口？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return

        # 尝试在关闭前终止后台线程，避免 QThread 未退出导致的崩溃
        self._stop_workers()
        super().closeEvent(event)

    # [新增] 处理页码变更的联动逻辑（仅向下联动）
    def on_page_number_changed(self, item, old_str, new_str):
        shift_toggle = getattr(self, "chk_auto_shift", None)
        if shift_toggle is None:
            return
        if not shift_toggle.isChecked():
            return

        old_val = self._parse_page_value(old_str)
        new_val = self._parse_page_value(new_str)
        if old_val is None or new_val is None:
            return
        delta = new_val - old_val

        if delta == 0:
            return

        current_item = item or self._current_editing_item
        if current_item is None:
            return

        items = self._list_items_preorder()
        try:
            idx = items.index(current_item)
        except ValueError:
            return

        self._changing_pages = True
        try:
            for it in items[idx + 1:]:
                page_val = self._parse_page_value(it.text(1))
                if page_val is not None:
                    updated_text = str(page_val + delta)
                    it.setText(1, updated_text)
                    it.setData(1, Qt.ItemDataRole.UserRole + 1, updated_text)
                    self._last_page_cache[id(it)] = updated_text
        finally:
            self._changing_pages = False

    def _populate_tree(self, candidates):
        self.tree.clear()
        parents = {0: self.tree.invisibleRootItem()}
        for item in candidates:
            level = max(1, int(item.get('level', 1)))
            parent = parents.get(level - 1, self.tree.invisibleRootItem())
            title = str(item.get('title', ''))
            page_value = self._parse_page_value(item.get('page', ''))
            if page_value is None:
                page_text = ""
            else:
                page_text = str(self._physical_page_to_display(page_value))
            tree_item = QTreeWidgetItem(parent, [title, page_text])
            tree_item.setFlags(tree_item.flags() | Qt.ItemFlag.ItemIsEditable)
            tree_item.setData(1, Qt.ItemDataRole.UserRole + 1, page_text)
            self._last_page_cache[id(tree_item)] = page_text
            parents[level] = tree_item
            # 清理比当前层级更深的父引用
            to_delete = [lvl for lvl in parents.keys() if lvl > level]
            for lvl in to_delete:
                parents.pop(lvl, None)
        self.tree.expandAll()
        self._diag(f"populate count={len(candidates)}")

    def _list_items_preorder(self):
        items = []
        def walk(parent):
            for i in range(parent.childCount()):
                child = parent.child(i)
                items.append(child)
                walk(child)
        walk(self.tree.invisibleRootItem())
        return items

    def _iter_tree_items(self):
        stack = [(self.tree.invisibleRootItem(), 0)]
        while stack:
            node, level = stack.pop()
            for i in reversed(range(node.childCount())):
                child = node.child(i)
                stack.append((child, level + 1))
            if node is not self.tree.invisibleRootItem():
                yield node, level

    def _last_page_or_default(self):
        last_page = 1
        for item in self._list_items_preorder()[-10:]:
            page_val = self._parse_page_value(item.text(1))
            if page_val is not None:
                last_page = max(last_page, page_val + 1)
        return last_page

    def add_row(self):
        target_parent = self.tree.currentItem() or self.tree.invisibleRootItem()
        page_text = str(self._last_page_or_default())
        new_item = QTreeWidgetItem(target_parent, ["新章节", page_text])
        new_item.setFlags(new_item.flags() | Qt.ItemFlag.ItemIsEditable)
        new_item.setData(1, Qt.ItemDataRole.UserRole + 1, page_text)
        self._last_page_cache[id(new_item)] = page_text
        self.tree.expandItem(target_parent)
        self.tree.setCurrentItem(new_item)

    def delete_row(self):
        selected = self.tree.selectedItems()
        for item in selected:
            parent = item.parent() or self.tree.invisibleRootItem()
            parent.removeChild(item)

    def on_apply(self):
        if self._busy:
            QMessageBox.information(self, "提示", "识别进行中，请稍候完成后再应用。")
            return
        toc_data = []
        for item, level in self._iter_tree_items():
            title = item.text(0).strip()
            page_str = item.text(1).strip()
            if not title or not page_str:
                continue

            try:
                display_page = int(page_str)
            except Exception:
                self.tree.setCurrentItem(item)
                QMessageBox.warning(self, "格式错误", f"条目“{title}”页码不是整数。")
                return

            page = self._display_page_to_physical(display_page)
            if page <= 0:
                self.tree.setCurrentItem(item)
                QMessageBox.warning(self, "格式错误", f"条目“{title}”对应的物理页码必须大于 0。")
                return
            if self._page_count > 0 and page > self._page_count:
                self.tree.setCurrentItem(item)
                QMessageBox.warning(self, "格式错误", f"条目“{title}”页码 {page} 超出文档总页数 {self._page_count}。")
                return

            toc_data.append([level, title, page])

        if not toc_data:
            QMessageBox.warning(self, "格式错误", "目录为空，请至少保留一条有效记录。")
            return

        self.final_toc = toc_data
        self._persist_page_range()
        self.accept()

    def _persist_page_range(self):
        if not self.repository or not self.filepath:
            return
        try:
            value = self.page_range_input.text().strip()
            if value:
                self.repository.save_toc_page_range(self.filepath, value)
        except Exception:
            pass

    def _diag(self, message: str):
        if not self._debug_toc:
            return
        try:
            ts = debug.timestamp()
            debug.append_logfile("toc_diag.log", [f"{ts} {message}"], enabled=True)
        except Exception:
            pass

    def _tree_to_nested(self):
        def serialize(node):
            page_val = self._parse_page_value(node.text(1))
            item = {
                "title": node.text(0),
                "page": page_val if page_val is not None else 0,
                "children": []
            }
            for i in range(node.childCount()):
                item["children"].append(serialize(node.child(i)))
            return item

        data = []
        root = self.tree.invisibleRootItem()
        for i in range(root.childCount()):
            data.append(serialize(root.child(i)))
        return data

    def _load_nested_json(self, data):
        self.tree.clear()

        def build(parent, obj):
            title = str(obj.get("title", ""))
            page = obj.get("page", 0)
            try:
                page_int = int(page)
            except Exception:
                page_int = 0
            page_text = str(page_int)
            node = QTreeWidgetItem(parent, [title, page_text])
            node.setFlags(node.flags() | Qt.ItemFlag.ItemIsEditable)
            node.setData(1, Qt.ItemDataRole.UserRole + 1, page_text)
            self._last_page_cache[id(node)] = page_text
            for child in obj.get("children", []) or []:
                build(node, child)

        if isinstance(data, list):
            for obj in data:
                if isinstance(obj, dict):
                    build(self.tree.invisibleRootItem(), obj)
        self.tree.expandAll()

    def import_json(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入目录 JSON", "", "JSON Files (*.json);;All Files (*)")
        if not path:
            return
        try:
            import json
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self._load_nested_json(data)
            QMessageBox.information(self, "完成", "已导入目录。")
        except Exception as exc:
            QMessageBox.warning(self, "导入失败", str(exc))

    def export_json(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出目录 JSON", "toc.json", "JSON Files (*.json);;All Files (*)")
        if not path:
            return
        try:
            import json
            data = self._tree_to_nested()
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            QMessageBox.information(self, "完成", "已导出目录。")
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
