from types import SimpleNamespace

from slicead.application.utils.capability_service import CapabilityService


class _FakeOrt:
    def __init__(self, providers):
        self._providers = providers

    def get_available_providers(self):
        return list(self._providers)


def _build_backend(*, has_rapid, rapid_cls, has_ort, providers):
    return SimpleNamespace(
        HAS_RAPID=has_rapid,
        RapidOCR=rapid_cls,
        HAS_ORT=has_ort,
        ort=_FakeOrt(providers),
    )


def test_capability_state_variant_a_supports_cpu_and_gpu():
    backend = _build_backend(
        has_rapid=True,
        rapid_cls=object,
        has_ort=True,
        providers=["CPUExecutionProvider", "CUDAExecutionProvider"],
    )
    service = CapabilityService(backend=backend)

    state = service.get_ocr_state()

    assert state.ocr_cpu_available is True
    assert state.ocr_gpu_available is True
    assert state.ocr_any_available is True
    assert state.unavailable_reason == ""


def test_capability_state_variant_b_supports_cpu_only():
    backend = _build_backend(
        has_rapid=True,
        rapid_cls=object,
        has_ort=True,
        providers=["CPUExecutionProvider"],
    )
    service = CapabilityService(backend=backend)

    state = service.get_ocr_state()

    assert state.ocr_cpu_available is True
    assert state.ocr_gpu_available is False
    assert state.ocr_any_available is True
    assert state.unavailable_reason == ""


def test_capability_state_variant_c_has_no_ocr():
    backend = _build_backend(
        has_rapid=False,
        rapid_cls=None,
        has_ort=False,
        providers=[],
    )
    service = CapabilityService(backend=backend)

    state = service.get_ocr_state()

    assert state.ocr_cpu_available is False
    assert state.ocr_gpu_available is False
    assert state.ocr_any_available is False
    assert state.unavailable_reason == "not_bundled"


def test_capability_state_detects_env_missing_when_rapid_unloadable():
    backend = _build_backend(
        has_rapid=True,
        rapid_cls=None,
        has_ort=True,
        providers=["CPUExecutionProvider"],
    )
    service = CapabilityService(backend=backend)

    state = service.get_ocr_state()

    assert state.ocr_any_available is False
    assert state.unavailable_reason == "env_missing"
