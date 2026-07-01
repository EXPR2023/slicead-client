from PySide6.QtCore import QObject, Signal, QRunnable, QThreadPool

class ScanWorkerSignals(QObject):
    result = Signal(str, str) # filepath, status

class AsyncScanWorker(QRunnable):
    """
    辅助 Worker：因为扫描是阻塞 IO 操作，需要由 Application 层提供
    一个能在 Qt 线程池中运行的包装器，或者由 UI 层自行封装。
    这里为了方便 UI 调用，提供一个简单的封装。
    """
    def __init__(self, pdf_service, filepath):
        super().__init__()
        self.pdf_service = pdf_service
        self.filepath = filepath
        self.signals = ScanWorkerSignals()

    def run(self):
        status = self.pdf_service.scan_structure_status(self.filepath)
        self.signals.result.emit(self.filepath, status)


from slicead.domain.models import StructureStatus

class BookService:
    """
    应用层服务：处理与 '书籍' 相关的业务流程。
    协调 Domain/Infrastructure (PdfService) 与 Data (LibraryRepository)。
    """
    def __init__(self, repository, pdf_service):
        self.repository = repository
        self.pdf_service = pdf_service
        self._thread_pool = QThreadPool()

    # --- 业务流程: 扫描与状态更新 ---

    def create_scan_worker(self, filepath) -> AsyncScanWorker:
        return AsyncScanWorker(self.pdf_service, filepath)

    def update_book_status(self, filepath, status_str):
        """更新书籍状态到数据库"""
        try:
            status = StructureStatus(status_str)
        except ValueError:
            status = StructureStatus.NONE
        self.repository.upsert_book(filepath, structure_status=status)

    # --- 业务流程: 扫描结果回调处理 ---
    # 新增: 供 UI 调用以统一处理扫描结果
    def handle_scan_result(self, filepath, status_str):
        self.update_book_status(filepath, status_str)

    # --- 业务流程: 修改目录 ---

    def apply_toc_to_book(self, filepath, toc_data):
        """
        流程：
        1. 调用 PDF 服务写入 TOC
        2. 更新数据库中的状态 (model-based)
        """
        # 1. 物理写入（先清洗数据，避免非法页码导致底层崩溃）
        safe_toc = []
        for entry in toc_data or []:
            if not isinstance(entry, (list, tuple)) or len(entry) < 3:
                continue
            try:
                level = int(entry[0]) if entry[0] else 1
                page = int(entry[2])
            except Exception:
                continue
            title = str(entry[1]).strip()
            if not title or page <= 0 or level <= 0:
                continue
            safe_toc.append([level, title, page])

        if not safe_toc:
            # 允许写入空目录，但保留日志便于诊断
            from slicead.app import debug
            debug.append_logfile("toc_diag.log", [f"{debug.timestamp()} safe_toc empty, writing empty toc"], enabled=True)
        self.pdf_service.write_toc(filepath, safe_toc)

        # 2. 状态扭转逻辑
        book = self.repository.get_book(filepath)
        old_status = book.structure_status if book else StructureStatus.NONE
        
        # 简单状态机逻辑
        new_status = old_status
        if old_status == StructureStatus.TEXT_ONLY:
            new_status = StructureStatus.STRUCTURED
        elif old_status == StructureStatus.IMAGE:
            new_status = StructureStatus.TOC_ONLY
        elif old_status == StructureStatus.NONE:
            new_status = StructureStatus.TOC_ONLY
            
        self.repository.upsert_book(filepath, structure_status=new_status)
        return new_status.value

    def get_book_toc(self, filepath):
        """读取 PDF 中已有的目录，若失败返回空列表。"""
        try:
            return self.pdf_service.get_toc(filepath) or []
        except Exception:
            return []

    # --- 业务流程: 导出单页 ---

    def export_single_page(self, filepath, page_index, output_path):
        self.pdf_service.export_page(filepath, page_index, output_path)
