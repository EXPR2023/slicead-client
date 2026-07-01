from __future__ import annotations

import re

from slicead.application.utils.build_variant import get_build_variant


APP_NAME = "Slicead"
APP_VERSION = "0.3.1-alpha"
APP_COPYRIGHT = "Copyright (C) 2026 Slicead contributors"
APP_LICENSE = "GNU AGPL-3.0-or-later"
DEFAULT_PORTAL_BASE_URL = "https://slicead.net"
DEFAULT_WINDOWS_INSTALLER_NAME = f"Slicead-{APP_VERSION}-C.exe"


def normalize_version(value: str) -> str:
    return str(value or "").strip().lstrip("vV")


def version_sort_key(value: str) -> tuple:
    clean = normalize_version(value)
    numbers = [int(x) for x in re.findall(r"\d+", clean.split("-", 1)[0].split("+", 1)[0])]
    while len(numbers) < 3:
        numbers.append(0)
    suffix = clean.split("-", 1)[1].split("+", 1)[0].lower() if "-" in clean else ""
    pre_rank = 0
    if suffix:
        for name, rank in (("dev", -4), ("alpha", -3), ("a", -3), ("beta", -2), ("b", -2), ("rc", -1)):
            if suffix.startswith(name):
                pre_rank = rank
                break
        else:
            pre_rank = -1
    suffix_number = 0
    match = re.search(r"\d+", suffix)
    if match:
        suffix_number = int(match.group(0))
    return tuple(numbers[:4] + [pre_rank, suffix_number])


def is_newer_version(latest: str, current: str) -> bool:
    latest_clean = normalize_version(latest)
    current_clean = normalize_version(current)
    if not latest_clean or not current_clean:
        return False
    return version_sort_key(latest_clean) > version_sort_key(current_clean)


def get_app_version_info() -> dict[str, str]:
    return {
        "name": APP_NAME,
        "version": APP_VERSION,
        "variant": get_build_variant(),
        "license": APP_LICENSE,
        "copyright": APP_COPYRIGHT,
    }
