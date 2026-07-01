from slicead.application.utils.app_info import is_newer_version, normalize_version


def test_normalize_version_trims_v_prefix():
    assert normalize_version("v0.3.0") == "0.3.0"
    assert normalize_version("  V1.0.0 ") == "1.0.0"


def test_is_newer_version_handles_prerelease_suffixes():
    assert is_newer_version("0.3.0", "0.2.0-alpha") is True
    assert is_newer_version("0.2.0", "0.2.0-alpha") is True
    assert is_newer_version("0.2.0-alpha", "0.2.0") is False
    assert is_newer_version("0.2.0-alpha", "0.2.0-alpha") is False
