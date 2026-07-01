import fitz
import os
import time  # Added time import for pause loop
import platform
import multiprocessing
import traceback
import warnings
from importlib.util import find_spec
from typing import Any, Callable, Optional, Tuple, List

# ---------------------------------------------------------------------------
# 防止 native 库（ONNX Runtime / MKL / OpenMP）在 QThread 中首次初始化时崩溃。
# 必须在任何可能触发这些库导入的代码之前设置。
# ---------------------------------------------------------------------------
_OCR_THREAD_SAFE_INITIALIZED = False


def _ensure_thread_safe_env():
    """确保 native 库的线程环境变量在首次加载前已设置。"""
    global _OCR_THREAD_SAFE_INITIALIZED
    if _OCR_THREAD_SAFE_INITIALIZED:
        return
    _OCR_THREAD_SAFE_INITIALIZED = True
    # 限制底层线程池大小，避免与 Qt 线程池冲突导致 oversubscription 或死锁
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    os.environ.setdefault("MKL_NUM_THREADS", "1")
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    # 注意：不在此处设置 CUDA_VISIBLE_DEVICES，因为某些版本的 ONNX Runtime
    # 在 CUDA_VISIBLE_DEVICES="" 时会挂起。GPU 检测由 OcrEngine.execute()
    # 内部的 _check_gpu_hardware / ort.get_available_providers 安全处理。

from slicead.domain.models import OcrSettings
from slicead.infrastructure.mupdf_logging import configure_mupdf_logging

configure_mupdf_logging()

# 模块导入时立即设置线程安全环境变量。此后无论在哪个线程中首次
# 调用 _load_rapidocr() / _load_ort() / _get_numpy()，native 库都
# 不会尝试创建超大线程池或在非主线程中初始化 CUDA。
_ensure_thread_safe_env()

# --- 强制导入逻辑 (OnnxRuntime) ---
HAS_ORT = bool(find_spec("onnxruntime"))
HAS_RAPID = bool(find_spec("rapidocr_onnxruntime"))
RapidOCR = None
_ORT_RUNTIME: Any = None
_RAPID_IMPORT_ATTEMPTED = False
_ORT_IMPORT_ATTEMPTED = False
OCR_RUNTIME_LAZY = True


def _load_ort():
    global HAS_ORT, _ORT_IMPORT_ATTEMPTED, _ORT_RUNTIME
    if _ORT_RUNTIME is not None:
        return _ORT_RUNTIME
    if _ORT_IMPORT_ATTEMPTED and _ORT_RUNTIME is None:
        return None
    _ensure_thread_safe_env()
    _ORT_IMPORT_ATTEMPTED = True
    try:
        import onnxruntime as ort_runtime
    except Exception:
        HAS_ORT = False
        _ORT_RUNTIME = None
        print("[OCR] onnxruntime import FAILED")
        return None
    HAS_ORT = True
    _ORT_RUNTIME = ort_runtime
    return _ORT_RUNTIME


def _load_rapidocr():
    global HAS_RAPID, RapidOCR, _RAPID_IMPORT_ATTEMPTED
    if RapidOCR is not None:
        return RapidOCR
    if _RAPID_IMPORT_ATTEMPTED and RapidOCR is None:
        return None
    _ensure_thread_safe_env()
    _RAPID_IMPORT_ATTEMPTED = True
    try:
        from rapidocr_onnxruntime import RapidOCR as rapid_cls
    except Exception:
        HAS_RAPID = False
        RapidOCR = None
        print("[OCR] rapidocr_onnxruntime import FAILED")
        return None
    HAS_RAPID = True
    RapidOCR = rapid_cls
    return RapidOCR


class _LazyOrtProxy:
    def get_available_providers(self):
        runtime = _load_ort()
        if runtime is None or not hasattr(runtime, "get_available_providers"):
            return []
        return runtime.get_available_providers()


ort: Any = _LazyOrtProxy()


def _get_numpy():
    # 延迟导入，避免在无 OCR 版本启动时触发 oneMKL 动态库加载。
    _ensure_thread_safe_env()
    import numpy as np
    return np


class OcrEngine:
    """
    基础设施层：OCR 引擎封装。
    负责具体的图像处理、OCR库调用与 PDF 重组。
    不依赖 Qt，是纯粹的业务逻辑执行者。
    """

    def __init__(self, settings: OcrSettings):
        self.settings = settings
        self.mode = settings.mode
        self.quality = settings.quality
        
        self.processing_dpi = 150
        if self.quality == "speed":
            self.processing_dpi = 72
        elif self.quality == "accuracy":
            self.processing_dpi = 300
        elif self.quality == "ultra":
            self.processing_dpi = 450
            
        self._cancel_requested = False
        self._pause_requested = False

    def cancel(self):
        self._cancel_requested = True
        # 取消时也要恢复暂停状态，以便线程能走到退出判断点
        self._pause_requested = False 

    def pause(self):
        self._pause_requested = True

    def resume(self):
        self._pause_requested = False

    def is_paused(self):
        return self._pause_requested

    def execute(self, 
                filepath: str, 
                on_progress: Optional[Callable[[int, int], None]] = None,
                on_status: Optional[Callable[[str], None]] = None,
                on_estimate: Optional[Callable[[str], None]] = None,
                on_warning: Optional[Callable[[str, str], None]] = None,
                output_path: Optional[str] = None
               ) -> Tuple[bool, str, str]:
        """
        执行 OCR 处理。
        返回: (Success, Message, OutputPath)
        """
        # 静态类型检查：RapidOCR 在导入失败时会被置为 None
        # 这里显式判断，避免 "无法调用类型为“None”的对象" 的告警
        if on_status:
            on_status("正在初始化 OCR 组件...")
        rapid_cls = _load_rapidocr()

        if (not HAS_RAPID) or (rapid_cls is None):
            return False, "未安装 rapidocr_onnxruntime，无法执行处理", ""

        # 计算输出路径
        if not output_path:
            base, ext = os.path.splitext(filepath)
            output_path = f"{base}_structural{ext}"

        try:
            np = _get_numpy()

            # --- 1. 环境检测 ---
            use_cuda = (self.mode == "gpu")
            actual_device = "CPU"

            if use_cuda:
                # [Fix] 显式处理 ort 未绑定的情况
                # HAS_ORT 需要在模块级别定义
                # 但在这里我们要预防局部作用域异常，再次确保 ort 可用
                if not HAS_ORT:
                    use_cuda = False
                    actual_device = "CPU (缺库)"
                else: 
                    # 此时 HAS_ORT 为 True，ort 模块应已全局导入
                    ort_providers = ort.get_available_providers()
                    if 'CUDAExecutionProvider' in ort_providers or 'TensorrtExecutionProvider' in ort_providers:
                        actual_device = "GPU (CUDA)"
                    else:
                        use_cuda = False
                        if self._check_gpu_hardware():
                            if on_warning: on_warning("降级警告", "有显卡但缺环境，已降级为 CPU。")
                            actual_device = "CPU (缺环境)"
                        else:
                            actual_device = "CPU (无显卡)"

            # --- 2. 参数计算与硬件检测 ---
            num_threads = self._get_optimal_thread_count(use_cuda)
            target_batch_size = self._get_optimal_batch_size(use_cuda)
            
            # [修正] 硬件准确性检测
            # RapidOCR 内部会自动处理 fallback，但我们这里显式确认 onnxruntime 的实际可用情况
            if use_cuda:
                # 虽然用户请求了 CUDA，但检查 onnxruntime 实际可见的 providers 列表
                try:
                    # 注意：不要在函数作用域再次绑定变量名 `ort`，否则会导致上方访问 `ort` 时出现 UnboundLocalError
                    ort_runtime = _load_ort()
                    if ort_runtime is None:
                        raise ImportError("onnxruntime is not available")
                    available_providers = ort_runtime.get_available_providers()
                    if 'CUDAExecutionProvider' not in available_providers:
                        actual_device = "CPU (库版本不匹配)"
                        use_cuda = False
                    else:
                        actual_device = "NVIDIA CUDA" if self._check_gpu_hardware() else "CUDA (Check Failed)"
                except ImportError:
                     actual_device = "CPU (无onnxruntime)"
                     use_cuda = False
            else:
                actual_device = "CPU (按需)"

            if on_status: 
                on_status(f"引擎: {actual_device} | 线程: {num_threads} | 目标Batch: {target_batch_size}")

            doc = fitz.open(filepath)
            total_pages = len(doc)

            # [新增] 尝试读取并保存原目录结构
            original_toc = []
            try:
                original_toc = doc.get_toc(simple=True)
            except Exception:
                pass

            # 检查是否已有隐藏文本
            has_existing_text = False
            for i in range(min(3, total_pages)):
                if len(doc[i].get_text()) > 50:
                    has_existing_text = True
                    break

            if has_existing_text and int(os.environ.get("SLICEAD_OCR_STRIP_TEXT", "0") or 0):
                print("[OCR] execute: stripping text layer (SLICEAD_OCR_STRIP_TEXT=1)...")
            elif has_existing_text:
                print("[OCR] execute: skipping text layer strip (set SLICEAD_OCR_STRIP_TEXT=1 to enable), OCR text will be written on top of existing PDF")
            if has_existing_text and int(os.environ.get("SLICEAD_OCR_STRIP_TEXT", "0") or 0):
                # 创建新PDF，只复制图像内容，去掉文本层。
                # 文本剥离只需保留视觉外观，使用较低 DPI 避免超长耗时
                # （OCR 实际处理时仍使用 processing_dpi 渲染）。
                _strip_dpi = min(self.processing_dpi, 96)
                _STRIP_FLUSH_INTERVAL = 150  # 每隔 N 页落盘以释放内存
                print(f"[OCR] execute: stripping text layer from {total_pages} pages at DPI={_strip_dpi}...")
                if on_status: on_status(f"正在剥离原有文本层 ({total_pages} 页)...")

                _strip_tmp_a = filepath + ".strip_tmp_a.pdf"
                _strip_tmp_b = filepath + ".strip_tmp_b.pdf"
                _strip_tmp_paths = [_strip_tmp_a, _strip_tmp_b]
                _strip_flush_toggle = 0  # 0→a, 1→b，轮流落盘避免 Windows 文件锁冲突
                new_doc = fitz.open()
                for page_num in range(total_pages):
                    if self._cancel_requested:
                        doc.close()
                        new_doc.close()
                        for _p in _strip_tmp_paths:
                            try:
                                if os.path.exists(_p):
                                    os.remove(_p)
                            except Exception:
                                pass
                        return False, "用户取消", ""

                    page = doc[page_num]
                    new_page = new_doc.new_page(width=page.rect.width, height=page.rect.height)
                    pix = page.get_pixmap(dpi=_strip_dpi, alpha=False)
                    new_page.insert_image(page.rect, pixmap=pix)
                    del pix  # 显式释放 C 层大对象，防止 Python GC 延迟导致内存累积

                    # 每页发射进度信号 + 释放 GIL。
                    # fitz 的 C 操作（get_pixmap/insert_image）在持有 GIL 期间
                    # 主线完全无法运行。每页结束后立即发信号并 sleep，
                    # 主线拿到 5ms 窗口处理 Qt 事件 → UI 持续响应。
                    if on_progress:
                        on_progress(page_num + 1, total_pages)
                    if (page_num + 1) % 20 == 0:
                        if on_status:
                            on_status(f"剥离文本层 {page_num + 1}/{total_pages}")
                    if (page_num + 1) % 100 == 0 or page_num == total_pages - 1:
                        print(f"[OCR] execute: text-strip page {page_num + 1}/{total_pages}")

                    # 分段落盘：每 N 页将 new_doc 落盘后重开，避免 760 页全在内存中 OOM
                    # 使用 A/B 双路径轮流落盘，避免 Windows 下 fitz.open 持有文件锁导致 save 失败
                    if (page_num + 1) % _STRIP_FLUSH_INTERVAL == 0 and page_num + 1 < total_pages:
                        try:
                            _flush_target = _strip_tmp_paths[_strip_flush_toggle]
                            new_doc.save(_flush_target, garbage=4, deflate=True)
                            new_doc.close()
                            new_doc = fitz.open(_flush_target)
                            _strip_flush_toggle = 1 - _strip_flush_toggle
                        except Exception as _flush_err:
                            print(f"[OCR] text-strip flush warning (page {page_num + 1}): {_flush_err}")

                    # 释放 GIL 5ms — 让主线处理刚发射的 progress 信号
                    time.sleep(0.005)

                # [新增] 恢复目录结构
                if original_toc and len(original_toc) > 0:
                     try:
                        new_doc.set_toc(original_toc)
                     except Exception as e:
                        if on_warning: on_warning("警告", f"恢复目录失败: {e}")

                doc.close()
                doc = new_doc
                # 清理临时落盘文件（new_doc 已含全量页面，临时文件可删除）
                for _p in _strip_tmp_paths:
                    try:
                        if os.path.exists(_p):
                            os.remove(_p)
                    except Exception:
                        pass
                print("[OCR] execute: text layer stripped, continuing to OCR...")
                if on_status: on_status("已去掉原有文本层，准备覆写。")

            # --- 图像质量分析与参数调整 ---
            det_db_thresh, det_db_box_thresh, det_db_unclip_ratio = self._analyze_image_quality(doc)
            if on_status: 
                on_status(f"参数: thresh={det_db_thresh:.2f}, box={det_db_box_thresh:.2f}, unclip={det_db_unclip_ratio:.2f}")

            # --- 字体设置 ---
            CJK_FONT_NAME = "china-s"  # 系统字体名称

            # --- 4. 预估时间 (初始静态估算) ---
            # 用户反馈预估时间过短，此处调大基准值以更保守
            base_time = 1.5
            if self.quality == "speed": base_time = 0.6 # 原 0.3
            elif self.quality == "accuracy": base_time = 5.0 # 原 2.5
            elif self.quality == "ultra": base_time = 8.0 # 原 4.0

            if use_cuda:
                base_time /= 4.0 # 从 /6.0 改为 /4.0
                warmup = 5.0
            else:
                warmup = 1.0

            est_sec = (base_time * total_pages) + warmup
            if on_estimate: on_estimate(f"预估: {int(est_sec)}秒 ({actual_device})")

            # --- 3. 初始化引擎 ---
            # 进一步收窄类型，便于 Pylance/pyright 理解 RapidOCR 一定可调用
            assert rapid_cls is not None
            ocr = rapid_cls(
                det_use_cuda=use_cuda,
                cls_use_cuda=use_cuda,
                rec_use_cuda=use_cuda,
                num_threads=num_threads,
                det_db_thresh=det_db_thresh,
                det_db_box_thresh=det_db_box_thresh,
                det_db_unclip_ratio=det_db_unclip_ratio

            )

            # --- 5. 动态 Batch 处理循环 ---
            current_index = 0
            start_time = time.time() # 记录开始时间用于动态计算

            while current_index < total_pages:
                while self._pause_requested:
                    if self._cancel_requested: break
                    time.sleep(0.5)
                    # 暂停时不计入 elapsed_time，需要修正 start_time
                    start_time += 0.5 
                
                if self._cancel_requested: break

                if current_index == 0:
                    current_batch_size = 1
                else:
                    current_batch_size = target_batch_size

                end_index = min(current_index + current_batch_size, total_pages)

                # A. 准备数据
                batch_images = []
                batch_indices = []
                batch_scales = []
                
                for i in range(current_index, end_index):
                    page = doc[i]
                    pix = page.get_pixmap(dpi=self.processing_dpi, alpha=False)

                    page_width = page.rect.width
                    pix_width = pix.width
                    actual_scale = page_width / pix_width if pix_width > 0 else 1
                    batch_scales.append(actual_scale)

                    # 图像增强
                    if self.quality in ["accuracy", "ultra"]:
                        try:
                            img_enhanced = self._enhance_image(pix)
                            batch_images.append(img_enhanced)
                        except:
                            img_arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, pix.n)
                            if pix.n > 3: img_arr = img_arr[..., :3]
                            batch_images.append(img_arr)
                    else:
                        img_arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, pix.n)
                        if pix.n > 3: img_arr = img_arr[..., :3]
                        batch_images.append(img_arr)

                    batch_indices.append(i)

                # B. 连续推理
                batch_results = []
                for idx, img in enumerate(batch_images):
                    if self._cancel_requested: break
                    
                    res, _ = ocr(img)
                    batch_results.append(res)

                    temp_progress = current_index + idx + 1
                    if on_progress: on_progress(temp_progress, total_pages)

                if self._cancel_requested: break

                # C. 批量写入 PDF
                for idx, result in enumerate(batch_results):
                    page_num = batch_indices[idx]
                    page = doc[page_num]

                    if result:
                        scale = batch_scales[idx]

                        for line in result:
                            box, text, score = line
                            if not box or not text: continue
                            
                            xs = [p[0] for p in box]
                            ys = [p[1] for p in box]
                            rect = fitz.Rect(min(xs) * scale, min(ys) * scale, max(xs) * scale, max(ys) * scale)

                            font = fitz.Font(CJK_FONT_NAME)
                            raw_fontsize = min(rect.height, max(8, rect.width / max(len(text), 1) * 1.1))
                            fontsize = max(1, int(raw_fontsize))
                            measured = font.text_length(text, fontsize)
                            if measured == 0: continue

                            scale_x = rect.width / measured
                            scale_x = max(0.5, min(2.0, scale_x))

                            tw = fitz.TextWriter(page.rect)
                            mat = fitz.Matrix(scale_x, 1)
                            tw.append(
                                pos=rect.bl,
                                text=text,
                                font=font,
                                fontsize=fontsize,
                            )
                            tw.write_text(page, morph=(rect.bl, mat), render_mode=3)

                current_index = end_index

                # 显式释放 GIL，避免主线事件循环饿死导致 UI 卡死
                time.sleep(0.005)

                # --- 动态修正预估时间 ---
                elapsed = time.time() - start_time
                if current_index > 0:
                    avg_time_per_page = elapsed / current_index
                    remaining_pages = total_pages - current_index
                    remaining_sec = int(remaining_pages * avg_time_per_page)
                    
                    if remaining_sec < 60:
                        time_str = f"{remaining_sec}s"
                    elif remaining_sec < 3600:
                        time_str = f"{remaining_sec // 60}m {remaining_sec % 60}s"
                    else:
                        time_str = f"{remaining_sec // 3600}h {(remaining_sec % 3600) // 60}m"
                        
                    if on_estimate: on_estimate(f"剩余 {time_str} ({actual_device})")

                if on_progress: on_progress(current_index, total_pages)
            
            if self._cancel_requested:
                doc.close()
                if os.path.exists(output_path):
                    try:
                        os.remove(output_path)
                    except: pass
                return False, "用户取消", ""

            # --- 6. 保存文件 ---
            if on_status: on_status("保存文件...")
            doc.save(output_path, garbage=4, deflate=True)
            doc.close()

            # 双重检查：如果保存过程中被取消（极小概率）
            if self._cancel_requested:
                if os.path.exists(output_path):
                    try: os.remove(output_path)
                    except: pass
                return False, "用户取消", ""
            
            return True, "处理完成", output_path

        except Exception as e:
            traceback.print_exc()
            return False, str(e), ""

    # --- Helpers ---

    def _enhance_image(self, pix):
        np = _get_numpy()

        if pix.n < 3:
            img_arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, pix.n)
            img_arr = np.repeat(img_arr, 3, axis=2)
        else:
            img_arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, pix.n)
            if pix.n > 3: img_arr = img_arr[..., :3]

        gamma = 0.7
        invGamma = 1.0 / gamma
        table = np.array([((i / 255.0) ** invGamma) * 255 for i in np.arange(0, 256)]).astype("uint8")
        
        return table[img_arr]

    def _check_gpu_hardware(self):
        try:
            if platform.system() == "Windows":
                import subprocess
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                cmd = "wmic path win32_VideoController get Name"
                result = subprocess.check_output(cmd, startupinfo=startupinfo, shell=True).decode()
                return "NVIDIA" in result.upper()
        except:
            pass
        return False

    def _get_optimal_thread_count(self, use_cuda):
        cpu_count = multiprocessing.cpu_count()
        if use_cuda:
            return 1
        else:
            return max(2, min(24, cpu_count // 2))

    def _get_optimal_batch_size(self, use_cuda):
        if not use_cuda:
            return 1
        if self.quality == "speed":
            return 64
        elif self.quality == "accuracy":
            return 16
        else:
            return 32

    def _analyze_image_quality(self, doc, sample_pages=3):
        np = _get_numpy()

        contrasts = []
        brightnesses = []
        noises = []

        gaussian_filter = None
        try:
            import importlib
            scipy_ndimage = importlib.import_module("scipy.ndimage")
            gaussian_filter = getattr(scipy_ndimage, "gaussian_filter", None)
        except Exception:
            gaussian_filter = None

        for i in range(min(sample_pages, len(doc))):
            page = doc[i]
            pix = page.get_pixmap(dpi=self.processing_dpi, alpha=False)
            img_arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, pix.n)
            if pix.n > 3: img_arr = img_arr[..., :3]

            contrast = np.std(img_arr)
            contrasts.append(contrast)
            brightness = np.mean(img_arr)
            brightnesses.append(brightness)
            
            if gaussian_filter is not None:
                smoothed = gaussian_filter(img_arr.astype(float), sigma=1)
                noise = np.mean(np.abs(img_arr.astype(float) - smoothed))
            else:
                noise = np.var(img_arr) / 100
            noises.append(noise)

        avg_contrast = np.mean(contrasts) if contrasts else 50
        avg_brightness = np.mean(brightnesses) if brightnesses else 127
        avg_noise = np.mean(noises) if noises else 0

        det_db_thresh = 0.2
        det_db_box_thresh = 0.5
        det_db_unclip_ratio = 1.8

        if avg_contrast < 30:
            det_db_thresh = 0.1
            det_db_box_thresh = 0.3
        elif avg_contrast > 60:
            det_db_thresh = 0.3
            det_db_box_thresh = 0.7

        if avg_noise > 10:
            det_db_unclip_ratio = 2.0
        elif avg_noise < 5:
            det_db_unclip_ratio = 1.5

        if avg_brightness < 100:
            det_db_thresh = max(0.05, det_db_thresh - 0.1)

        return det_db_thresh, det_db_box_thresh, det_db_unclip_ratio
