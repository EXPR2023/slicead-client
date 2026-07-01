from slicead.domain.models import StyleSettings
from slicead.ui.styles.theme_manager import ThemeEngine


def test_zen_theme_stylesheet_covers_key_states():
    palette = ThemeEngine.resolve_palette(StyleSettings(theme_preset="zen"))
    qss = ThemeEngine.generate_stylesheet(palette)

    assert "QCheckBox::indicator:checked" in qss
    assert "QPushButton:checked" in qss
    assert "QToolButton:checked" in qss
    assert "QComboBox::drop-down" in qss
    assert palette.accent in qss


def test_custom_theme_has_safety_fallback_for_invalid_or_low_contrast_input():
    settings = StyleSettings(
        theme_preset="custom",
        primary_color="invalid",
        secondary_color="#ffffff",
        background_color="#ffffff",
        text_color="#ffffff",
    )

    palette = ThemeEngine.resolve_palette(settings)

    assert palette.accent.startswith("#")
    assert ThemeEngine.contrast_ratio(palette.text_primary, palette.bg_primary) >= 4.5
    assert ThemeEngine.contrast_ratio(palette.accent, palette.bg_primary) >= 3.0


def test_custom_theme_derives_background_from_visible_primary_and_secondary():
    settings = StyleSettings(
        theme_preset="custom",
        primary_color="#ff8800",
        secondary_color="#202225",
        background_color="#ffffff",
        text_color="#ffffff",
    )

    palette = ThemeEngine.resolve_palette(settings)
    expected_bg = ThemeEngine.derive_custom_background_color("#ff8800", "#202225")

    assert palette.bg_primary == expected_bg
    assert palette.bg_primary != "#ffffff"
    assert palette.bg_secondary == "#202225"
    assert ThemeEngine.contrast_ratio(palette.text_primary, palette.bg_primary) >= 4.5


def test_generate_stylesheet_uses_cache_for_same_palette_signature():
    palette = ThemeEngine.resolve_palette(StyleSettings(theme_preset="cyber"))

    qss_1 = ThemeEngine.generate_stylesheet(palette)
    qss_2 = ThemeEngine.generate_stylesheet(palette)

    assert qss_1 == qss_2


def test_custom_theme_secondary_surface_hierarchy_for_titlebar_and_cards():
    settings = StyleSettings(
        theme_preset="custom",
        primary_color="#4f86f7",
        secondary_color="#355b88",
        background_color="#10161f",
        text_color="#f3f4f6",
    )

    palette = ThemeEngine.resolve_palette(settings)
    tokens = ThemeEngine._derive_surface_tokens(palette)
    qss = ThemeEngine.generate_stylesheet(palette)

    assert tokens["surface_1"] == palette.bg_secondary
    assert tokens["titlebar"] != palette.bg_primary
    assert tokens["card"] != palette.bg_primary
    assert tokens["titlebar"] != tokens["card"]

    assert f"background-color: {tokens['titlebar']}" in qss
    assert f"background-color: {tokens['card']}" in qss
    assert "QFrame#BookCard" in qss
    assert "QFrame#QuickAccessSlotFilled" in qss


def test_combobox_drop_down_background_uses_secondary_surface_chain_not_accent_hover():
    palette = ThemeEngine.resolve_palette(StyleSettings(theme_preset="zen"))
    tokens = ThemeEngine._derive_surface_tokens(palette)
    qss = ThemeEngine.generate_stylesheet(palette)

    hover_block = qss.split("QComboBox::drop-down:hover", 1)[1].split("}", 1)[0]
    on_block = qss.split("QComboBox::drop-down:on", 1)[1].split("}", 1)[0]

    assert f"background-color: {tokens['surface_2']}" in qss
    assert f"background-color: {tokens['card']}" in hover_block
    assert palette.accent_hover not in hover_block
    assert f"background-color: {ThemeEngine._adjust_toward(tokens['surface_2'], palette.bg_primary, 0.24)}" in on_block
