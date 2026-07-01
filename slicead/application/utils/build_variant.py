import os


def get_build_variant() -> str:
    variant = str(os.environ.get("SLICEAD_BUILD_VARIANT") or os.environ.get("SLICEAD_VARIANT") or "A").strip().upper()
    if variant not in {"A", "B", "C"}:
        return "A"
    return variant


def is_vector_index_enabled() -> bool:
    return get_build_variant() != "C"


def is_vector_retrieval_enabled() -> bool:
    return True
