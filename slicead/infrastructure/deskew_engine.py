import io
import math
import os
import statistics
import time
import traceback
from typing import Callable, Optional, Tuple

import fitz

from slicead.domain.models import OcrSettings
from slicead.infrastructure import ocr_engine


class DeskewEngine:
    """
    独立的 PDF 图像倾斜校正引擎。

    这里只负责根据 OCR 检测框估算页面倾角并覆盖页面图像，不新增文本层。
    对已 OCR 的文件执行时，会尽量保留已有隐藏文本层。
    """

    ANGLE_TRIGGER_DEGREES = 0.2
    MAX_DESKEW_DEGREES = 12.0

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
        self._pause_requested = False

    def pause(self):
        self._pause_requested = True

    def resume(self):
        self._pause_requested = False

    def is_paused(self):
        return self._pause_requested

    def execute(
        self,
        filepath: str,
        on_progress: Optional[Callable[[int, int], None]] = None,
        on_status: Optional[Callable[[str], None]] = None,
        output_path: Optional[str] = None,
    ) -> Tuple[bool, str, str]:
        if on_status:
            on_status("正在初始化 OCR 组件...")
        rapid_cls = ocr_engine._load_rapidocr()
        if (not ocr_engine.HAS_RAPID) or (rapid_cls is None):
            return False, "未安装 rapidocr_onnxruntime，无法执行倾斜校正", ""

        clean_path = str(filepath or "").strip()
        if not clean_path or not os.path.isfile(clean_path):
            return False, "书籍文件不存在，无法执行倾斜校正", ""

        if not output_path:
            base, ext = os.path.splitext(clean_path)
            output_path = f"{base}_deskewed{ext}"

        try:
            np = ocr_engine._get_numpy()
            use_cuda = str(self.mode or "").lower() == "gpu"
            num_threads = 1 if use_cuda else max(2, min(24, (os.cpu_count() or 2) // 2))

            if on_status:
                on_status("正在初始化倾斜校正引擎...")

            assert rapid_cls is not None
            ocr = rapid_cls(
                det_use_cuda=use_cuda,
                cls_use_cuda=use_cuda,
                rec_use_cuda=use_cuda,
                num_threads=num_threads,
            )

            doc = fitz.open(clean_path)
            total_pages = len(doc)
            corrected_pages = 0
            start_time = time.time()

            for page_index in range(total_pages):
                while self._pause_requested:
                    if self._cancel_requested:
                        break
                    time.sleep(0.2)
                    start_time += 0.2
                if self._cancel_requested:
                    break

                page = doc[page_index]
                pix = page.get_pixmap(dpi=self.processing_dpi, alpha=False)
                img_arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, pix.n)
                if pix.n > 3:
                    img_arr = img_arr[..., :3]

                result, _ = ocr(img_arr)
                angle = self._estimate_skew_angle(result or [])
                if self._should_apply_angle(angle):
                    if on_status:
                        on_status(f"正在校正第 {page_index + 1} 页倾斜 ({angle:.2f}°)...")
                    self._rewrite_page_with_rotation(page, pix, img_arr, angle)
                    corrected_pages += 1
                elif on_status:
                    elapsed = max(0.1, time.time() - start_time)
                    done = page_index + 1
                    remaining = int(((total_pages - done) * elapsed) / max(1, done))
                    on_status(f"倾斜校正中... 剩余约 {remaining}s")

                if callable(on_progress):
                    on_progress(page_index + 1, total_pages)

            if self._cancel_requested:
                doc.close()
                return False, "用户取消", ""

            if corrected_pages <= 0:
                doc.close()
                return True, "未检测到需要校正的倾斜", clean_path

            if on_status:
                on_status("正在保存倾斜校正结果...")
            doc.save(output_path, garbage=4, deflate=True)
            doc.close()
            return True, f"倾斜校正完成，已校正 {corrected_pages} 页", output_path

        except Exception as exc:
            traceback.print_exc()
            return False, str(exc), ""

    @classmethod
    def _should_apply_angle(cls, angle: float) -> bool:
        value = abs(float(angle or 0.0))
        return cls.ANGLE_TRIGGER_DEGREES <= value <= cls.MAX_DESKEW_DEGREES

    @staticmethod
    def _estimate_skew_angle(result: list) -> float:
        angles = []
        for line in result or []:
            try:
                box, text, _score = line
            except Exception:
                continue
            if not box or len(box) < 2 or not str(text or "").strip():
                continue
            try:
                dx = float(box[1][0]) - float(box[0][0])
                dy = float(box[1][1]) - float(box[0][1])
            except Exception:
                continue
            if abs(dx) < 1e-6:
                continue
            angle = math.degrees(math.atan2(dy, dx))
            if abs(angle) <= DeskewEngine.MAX_DESKEW_DEGREES:
                angles.append(angle)
        if not angles:
            return 0.0
        return float(statistics.median(angles))

    @staticmethod
    def _rewrite_page_with_rotation(page, pix, img_arr, angle: float):
        from PIL import Image

        if pix.n == 1:
            img = img_arr[..., 0]
            pil_img = Image.fromarray(img, mode="L")
        else:
            if pix.n > 3:
                img_arr = img_arr[..., :3]
            pil_img = Image.fromarray(img_arr, mode="RGB")

        bg_color = pil_img.getpixel((0, 0))
        pil_rotated = pil_img.rotate(float(angle), fillcolor=bg_color, expand=False)

        img_byte_arr = io.BytesIO()
        pil_rotated.save(img_byte_arr, format="JPEG", quality=95)
        img_bytes = img_byte_arr.getvalue()

        if isinstance(bg_color, int):
            r = g = b = bg_color
        elif isinstance(bg_color, float):
            r = g = b = int(bg_color)
        elif isinstance(bg_color, tuple) and len(bg_color) >= 3:
            r = int(bg_color[0])
            g = int(bg_color[1])
            b = int(bg_color[2])
        else:
            r = g = b = 255
        pdf_color = (r / 255.0, g / 255.0, b / 255.0)

        page.draw_rect(page.rect, color=pdf_color, fill=pdf_color, overlay=True)
        page.insert_image(page.rect, stream=img_bytes, overlay=True)
