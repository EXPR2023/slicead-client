from pathlib import Path

from PIL import Image


REPO_ROOT = Path(__file__).resolve().parents[2]


def test_app_icon_contains_desktop_scale_frames():
    icon_path = REPO_ROOT / "slicead" / "assets" / "sliceadsc.ico"
    image = Image.open(icon_path)

    assert {(48, 48), (64, 64), (128, 128), (256, 256)}.issubset(image.ico.sizes())


def test_inno_shortcuts_use_installed_icon_file():
    setup_script = (REPO_ROOT / "setup.iss").read_text(encoding="utf-8")

    assert 'Source: "{#MyIconFile}"; DestDir: "{app}"; Flags: ignoreversion' in setup_script
    assert 'Name: "{autoprograms}\\{#MyAppName}"' in setup_script
    assert 'Name: "{autodesktop}\\{#MyAppName}"' in setup_script
    assert 'IconFilename: "{app}\\sliceadsc.ico"; IconIndex: 0' in setup_script
