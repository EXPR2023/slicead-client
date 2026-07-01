from slicead.application.utils.build_variant import get_build_variant, is_vector_index_enabled, is_vector_retrieval_enabled


def test_build_variant_defaults_to_a(monkeypatch):
    monkeypatch.delenv("SLICEAD_BUILD_VARIANT", raising=False)
    monkeypatch.delenv("SLICEAD_VARIANT", raising=False)

    assert get_build_variant() == "A"
    assert is_vector_index_enabled() is True
    assert is_vector_retrieval_enabled() is True


def test_build_variant_c_disables_vector_index(monkeypatch):
    monkeypatch.setenv("SLICEAD_BUILD_VARIANT", "C")

    assert get_build_variant() == "C"
    assert is_vector_index_enabled() is False
    assert is_vector_retrieval_enabled() is True
