from dataclasses import dataclass


@dataclass(frozen=True)
class CapabilityHint:
    code: str
    title: str
    message: str


OCR_NOT_BUNDLED = CapabilityHint(
    code="OCR_NOT_BUNDLED",
    title="OCR 不可用",
    message="当前发行版未内置 OCR 组件，无法启动 OCR 任务。",
)

OCR_ENV_MISSING = CapabilityHint(
    code="OCR_ENV_MISSING",
    title="OCR 环境异常",
    message="检测到 OCR 依赖不完整，请重新安装或切换到完整发行版。",
)

GPU_NOT_BUNDLED = CapabilityHint(
    code="GPU_NOT_BUNDLED",
    title="GPU OCR 不可用",
    message="当前环境不支持 GPU OCR，请在设置中切换为 CPU 模式后重试。",
)

MODEL_VISION_REQUIRED = CapabilityHint(
    code="MODEL_VISION_REQUIRED",
    title="AI 识别不可用",
    message="当前配置下无法走 OCR 回退，请切换到支持视觉的模型后重试。",
)


def format_hint_message(hint: CapabilityHint) -> str:
    return f"[{hint.code}] {hint.message}"
