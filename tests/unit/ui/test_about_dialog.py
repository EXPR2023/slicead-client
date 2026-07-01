from slicead.ui.about_dialog import AboutSliceadDialog


class _FakeApp:
    def get_app_version_info(self):
        return {
            "name": "Slicead",
            "version": "0.2.0-alpha",
            "variant": "C",
            "license": "GNU AGPL-3.0-or-later",
            "copyright": "Copyright (C) 2026 Slicead contributors",
        }

    def get_terms_url(self):
        return "https://slicead.net/terms"

    def get_copyright_url(self):
        return "https://slicead.net/copyright"

    def get_download_page_url(self):
        return "https://slicead.net/download"

    def get_update_manifest_url(self):
        return "https://slicead.net/api/app/update"


def test_about_dialog_contains_links_and_update_controls(qapp):
    dialog = AboutSliceadDialog(_FakeApp())

    assert dialog.windowTitle() == "关于 Slicead"
    assert dialog.current_version == "0.2.0-alpha"
    assert dialog.btn_check.text() == "检查更新"
    assert dialog.btn_install.text() == "下载并安装"
    assert dialog.btn_install.isEnabled() is False
    assert "服务条款" in dialog._build_links_html()
    assert "版权信息" in dialog._build_links_html()
    assert "QLabel {" in dialog.styleSheet()
    assert "background: transparent" in dialog.styleSheet()
