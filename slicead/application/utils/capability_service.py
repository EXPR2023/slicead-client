from dataclasses import dataclass
from importlib.util import find_spec

from slicead.application.utils import capability_messages as hints
from slicead.infrastructure import ocr_engine as ocr_backend


@dataclass(frozen=True)
class CapabilityState:
    ocr_cpu_available: bool
    ocr_gpu_available: bool
    ocr_any_available: bool
    unavailable_reason: str


class CapabilityService:
    def __init__(self, backend: object = ocr_backend):
        self._backend = backend

    def get_ocr_state(self) -> CapabilityState:
        has_rapid, rapid_cls, bundled_hint = self._probe_rapidocr_state()
        has_ort = bool(getattr(self._backend, "HAS_ORT", False))

        if has_rapid and rapid_cls is None:
            return CapabilityState(
                ocr_cpu_available=False,
                ocr_gpu_available=False,
                ocr_any_available=False,
                unavailable_reason="env_missing",
            )

        cpu_available = has_rapid and rapid_cls is not None
        lazy_backend = bool(getattr(self._backend, "OCR_RUNTIME_LAZY", False))
        runtime_loaded = getattr(self._backend, "RapidOCR", None) is not None
        if lazy_backend and not runtime_loaded:
            # 延迟加载模式下 RapidOCR 尚未导入，但 CUDA 可用性可独立探测：
            # _has_cuda_provider() 通过 _LazyOrtProxy 按需加载 onnxruntime 检测 GPU 提供程序。
            gpu_available = has_rapid and has_ort and self._has_cuda_provider()
        else:
            gpu_available = cpu_available and has_ort and self._has_cuda_provider()
        any_available = cpu_available

        unavailable_reason = ""
        if not any_available:
            unavailable_reason = "env_missing" if bundled_hint else "not_bundled"

        return CapabilityState(
            ocr_cpu_available=cpu_available,
            ocr_gpu_available=gpu_available,
            ocr_any_available=any_available,
            unavailable_reason=unavailable_reason,
        )

    def validate_ocr_request(self, mode: str) -> hints.CapabilityHint | None:
        state = self.get_ocr_state()

        if not state.ocr_any_available:
            return self._build_ocr_unavailable_hint(state)

        if str(mode).lower() == "gpu" and not state.ocr_gpu_available:
            if (
                bool(getattr(self._backend, "OCR_RUNTIME_LAZY", False))
                and bool(getattr(self._backend, "HAS_RAPID", False))
                and bool(getattr(self._backend, "HAS_ORT", False))
            ):
                return None
            return hints.GPU_NOT_BUNDLED

        return None

    def validate_ai_toc_request(self, mode: str, vision_capable: bool) -> hints.CapabilityHint | None:
        if vision_capable:
            return None

        ocr_issue = self.validate_ocr_request(mode)
        if ocr_issue is None:
            return None

        if ocr_issue.code in {"OCR_NOT_BUNDLED", "OCR_ENV_MISSING"}:
            return hints.MODEL_VISION_REQUIRED

        return ocr_issue

    def _has_cuda_provider(self) -> bool:
        providers_runtime = getattr(self._backend, "ort", None)
        if not providers_runtime or not hasattr(providers_runtime, "get_available_providers"):
            return False
        try:
            providers = providers_runtime.get_available_providers()
        except Exception:
            return False
        return (
            "CUDAExecutionProvider" in providers
            or "TensorrtExecutionProvider" in providers
        )

    def _build_ocr_unavailable_hint(self, state: CapabilityState) -> hints.CapabilityHint:
        if state.unavailable_reason == "env_missing":
            return hints.OCR_ENV_MISSING
        return hints.OCR_NOT_BUNDLED

    def _probe_rapidocr_state(self) -> tuple[bool, object | None, bool]:
        has_rapid = bool(getattr(self._backend, "HAS_RAPID", False))
        rapid_cls = getattr(self._backend, "RapidOCR", None)

        # 仅在真实运行后端上做自动探测，避免测试注入 backend 被本机环境污染。
        bundled_hint = False
        if self._backend is ocr_backend:
            bundled_hint = bool(find_spec("rapidocr_onnxruntime"))

        if has_rapid and rapid_cls is not None:
            return True, rapid_cls, True

        if has_rapid and rapid_cls is None and bool(getattr(self._backend, "OCR_RUNTIME_LAZY", False)):
            return True, object, True

        if has_rapid and rapid_cls is None:
            # 后端声明 rapidocr 存在但类未加载成功，判定为环境不满足。
            return False, None, True

        if bundled_hint:
            # 尝试在运行时恢复导入，避免模块初始化早期失败导致的误判。
            try:
                from rapidocr_onnxruntime import RapidOCR as lazy_rapid

                return True, lazy_rapid, True
            except Exception:
                return False, None, True

        return False, None, False
