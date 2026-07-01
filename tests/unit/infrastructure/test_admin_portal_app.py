import json


from slicead.infrastructure.admin_portal import app as admin_portal_app


def _build_test_app(monkeypatch, tmp_path):
    monkeypatch.setenv("SLICEAD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ADMIN_USERNAMES", "3219697145")
    app = admin_portal_app.create_admin_portal_app()
    app.config["TESTING"] = True
    return app


def test_portal_login_admin_bridges_to_admin_session(monkeypatch, tmp_path):
    app = _build_test_app(monkeypatch, tmp_path)

    def _fake_sync_api_post(path, payload):
        assert path == "/api/auth/login"
        assert payload["username"] == "3219697145"
        return 200, {"session_token": "token-admin"}

    monkeypatch.setattr(admin_portal_app, "_sync_api_post", _fake_sync_api_post)

    client = app.test_client()
    resp = client.post(
        "/api/portal/login",
        data=json.dumps({"username": "3219697145", "password": "secret"}),
        content_type="application/json",
    )
    payload = resp.get_json()

    assert resp.status_code == 200
    assert payload["ok"] is True
    assert payload["is_admin"] is True
    assert payload["admin_dashboard_url"] == "/admin"
    assert payload["redirect_url"] == "/admin"

    dashboard = client.get("/admin")
    assert dashboard.status_code == 200


def test_portal_login_normal_user_keeps_admin_protected(monkeypatch, tmp_path):
    app = _build_test_app(monkeypatch, tmp_path)
    from slicead.infrastructure.admin_portal import app as admin_portal_app

    def _fake_sync_api_post(path, payload):
        if path == "/api/auth/register":
            return 200, {"message": "ok"}
        if path == "/api/auth/login":
            assert payload["username"] == "alice"
            return 200, {"session_token": "token-user"}
        raise AssertionError(path)

    monkeypatch.setattr(admin_portal_app, "_sync_api_post", _fake_sync_api_post)

    # Mock verification code check
    import time
    from slicead.infrastructure.admin_portal import app as admin_portal_app
    admin_portal_app.VERIFICATION_CODES["alice@example.com"] = {"code": "123456", "timestamp": time.time()}

    client = app.test_client()
    register = client.post(
        "/api/portal/register",
        data=json.dumps({
            "username": "alice", 
            "password": "secret123", 
            "email": "alice@example.com",
            "verify_code": "123456"
        }),
        content_type="application/json",
    )
    assert register.status_code == 200

    resp = client.post(
        "/api/portal/login",
        data=json.dumps({"username": "alice", "password": "secret123"}),
        content_type="application/json",
    )
    payload = resp.get_json()

    assert resp.status_code == 200
    assert payload["ok"] is True
    assert payload["is_admin"] is False
    assert payload["redirect_url"] == "/"

    dashboard = client.get("/admin", follow_redirects=False)
    assert dashboard.status_code == 302
    assert "/login" in str(dashboard.headers.get("Location", ""))


def test_portal_pages_available(monkeypatch, tmp_path):
    app = _build_test_app(monkeypatch, tmp_path)
    client = app.test_client()

    login_page = client.get("/login")
    register_page = client.get("/register")
    forgot_password_page = client.get("/forgot_password")
    home_page = client.get("/")
    docs_page = client.get("/docs", follow_redirects=False)
    subscription_page = client.get("/subscription")
    terms_page = client.get("/terms")
    copyright_page = client.get("/copyright")
    security_page = client.get("/security")
    privacy_page = client.get("/privacy")
    cloud_library_terms_page = client.get("/cloud-library-terms")
    ai_data_processing_page = client.get("/ai-data-processing")
    i18n_script = client.get("/static/portal_i18n.js")
    favicon = client.get("/favicon.ico")

    assert login_page.status_code == 200
    assert "Secure Login" in login_page.get_data(as_text=True)
    assert 'rel="icon"' in login_page.get_data(as_text=True)
    assert 'href="/favicon.ico"' in login_page.get_data(as_text=True)
    assert 'aria-label="返回 Slicead 主页"' in login_page.get_data(as_text=True)
    assert 'href="/"' in login_page.get_data(as_text=True)
    assert register_page.status_code == 200
    assert "Registration" in register_page.get_data(as_text=True)
    assert 'aria-label="返回 Slicead 主页"' in register_page.get_data(as_text=True)
    assert 'href="/"' in register_page.get_data(as_text=True)
    assert forgot_password_page.status_code == 200
    assert "Reset Password" in forgot_password_page.get_data(as_text=True)
    assert 'aria-label="返回 Slicead 主页"' in forgot_password_page.get_data(as_text=True)
    assert 'href="/"' in forgot_password_page.get_data(as_text=True)
    home_html = home_page.get_data(as_text=True)
    assert home_page.status_code == 200
    assert "sharePageBtn" in home_html
    assert 'rel="icon"' in home_html
    assert 'href="/favicon.ico"' in home_html
    assert "shareStatus" in home_html
    assert "portal_i18n.js" in home_html
    assert 'href="/docs"' in home_html
    assert 'href="/subscription"' in home_html
    assert "文档" in home_html
    assert "订阅" in home_html
    assert "navigator.share" in home_html
    assert "navigator.clipboard" in home_html
    assert "terminal" not in home_html.lower()
    assert "终端" not in home_html
    assert docs_page.status_code == 302
    assert docs_page.headers["Location"] == "https://expr2023.github.io/slicead-client/user_documentation/"
    download_page = client.get("/download")
    assert download_page.status_code == 200
    assert "用户文档" in download_page.get_data(as_text=True)
    assert "https://github.com/EXPR2023/slicead-client" in download_page.get_data(as_text=True)
    assert "https://github.com/EXPR2023/slicead-client/releases" in download_page.get_data(as_text=True)
    assert "downloads/Slicead-0.3.1-alpha-C.exe" in download_page.get_data(as_text=True)
    assert subscription_page.status_code == 200
    assert "订阅与会员" in subscription_page.get_data(as_text=True)
    assert "200 MB" in subscription_page.get_data(as_text=True)
    assert terms_page.status_code == 200
    assert "Slicead 用户协议" in terms_page.get_data(as_text=True)
    assert copyright_page.status_code == 200
    assert "AGPL-3.0-or-later" in copyright_page.get_data(as_text=True)
    assert security_page.status_code == 200
    assert "Slicead 安全说明" in security_page.get_data(as_text=True)
    assert privacy_page.status_code == 200
    assert "Slicead 隐私政策" in privacy_page.get_data(as_text=True)
    assert cloud_library_terms_page.status_code == 200
    assert "云书库版权与使用条款" in cloud_library_terms_page.get_data(as_text=True)
    assert ai_data_processing_page.status_code == 200
    assert i18n_script.status_code == 200
    assert favicon.status_code == 200
    assert favicon.mimetype == "image/x-icon"
    assert "data-slicead-i18n-switcher" in i18n_script.get_data(as_text=True)
    assert "AI 数据处理说明" in ai_data_processing_page.get_data(as_text=True)


def test_admin_can_edit_user_documentation(monkeypatch, tmp_path):
    monkeypatch.setenv("USER_DOCUMENTATION_PUBLIC_URL", "")
    monkeypatch.setenv("USER_DOCUMENTATION_EDIT_URL", "")
    app = _build_test_app(monkeypatch, tmp_path)
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["admin_authenticated"] = True
        sess["admin_username"] = "3219697145"
        sess["portal_username"] = "3219697145"
        sess["portal_is_admin"] = True

    content = "# Custom Docs\n\nAdmin editable docs content."
    resp = client.post("/docs", data={"document": content}, follow_redirects=True)
    html = resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert "Admin editable docs content." in html
    assert "管理员编辑" in html


def test_user_documentation_can_redirect_to_github_pages(monkeypatch, tmp_path):
    monkeypatch.setenv("USER_DOCUMENTATION_PUBLIC_URL", "https://expr2023.github.io/slicead-client/user_documentation/")
    monkeypatch.setenv(
        "USER_DOCUMENTATION_EDIT_URL",
        "https://github.com/EXPR2023/slicead-client/edit/main/docs/user_documentation.md",
    )
    app = _build_test_app(monkeypatch, tmp_path)
    client = app.test_client()

    docs = client.get("/docs", follow_redirects=False)

    assert docs.status_code == 302
    assert docs.headers["Location"] == "https://expr2023.github.io/slicead-client/user_documentation/"

    with client.session_transaction() as sess:
        sess["admin_authenticated"] = True
        sess["admin_username"] = "3219697145"
        sess["portal_username"] = "3219697145"
        sess["portal_is_admin"] = True

    manage = client.get("/docs/manage")
    manage_html = manage.get_data(as_text=True)
    edit = client.get("/docs/edit", follow_redirects=False)

    assert manage.status_code == 200
    assert "打开 GitHub Pages 文档" in manage_html
    assert "在 GitHub 编辑用户文档" in manage_html
    assert edit.status_code == 302
    assert edit.headers["Location"] == "https://github.com/EXPR2023/slicead-client/edit/main/docs/user_documentation.md"


def test_app_update_manifest_reports_newer_version(monkeypatch, tmp_path):
    app = _build_test_app(monkeypatch, tmp_path)
    client = app.test_client()
    monkeypatch.setenv("SLICEAD_LATEST_VERSION", "0.3.0")
    monkeypatch.setenv("SLICEAD_LATEST_INSTALLER_URL", "https://slicead.net/static/downloads/Slicead-0.3.0-C.exe")

    resp = client.get("/api/app/update?current_version=0.2.0-alpha&variant=C")
    payload = resp.get_json()

    assert resp.status_code == 200
    assert payload["ok"] is True
    assert payload["latest_version"] == "0.3.0"
    assert payload["update_available"] is True
    assert payload["installer_url"].endswith("Slicead-0.3.0-C.exe")


def test_app_update_manifest_infers_version_from_portal_installer_marker(monkeypatch, tmp_path):
    app = _build_test_app(monkeypatch, tmp_path)
    downloads = tmp_path / "static" / "downloads"
    downloads.mkdir(parents=True)
    (downloads / "PORTAL_INSTALLER_ORIGINAL_NAME").write_text("Slicead-0.4.1-C.exe", encoding="utf-8")
    monkeypatch.setattr(app, "static_folder", str(tmp_path / "static"))

    client = app.test_client()
    resp = client.get("/api/app/update?current_version=0.4.0&variant=C")
    payload = resp.get_json()

    assert resp.status_code == 200
    assert payload["latest_version"] == "0.4.1"
    assert payload["update_available"] is True
    assert payload["installer_url"].endswith("downloads/Slicead-0.4.1-C.exe")


def test_app_update_manifest_returns_incremental_patch_for_c_variant(monkeypatch, tmp_path):
    app = _build_test_app(monkeypatch, tmp_path)
    static_root = tmp_path / "static"
    updates = static_root / "updates" / "C"
    updates.mkdir(parents=True)
    (updates / "latest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "app": "Slicead",
                "variant": "C",
                "latest_version": "0.4.2",
                "files_manifest_path": "updates/C/0.4.2/files_manifest.json",
                "patches": [
                    {
                        "from_version": "0.4.1",
                        "to_version": "0.4.2",
                        "patch_path": "updates/C/0.4.1_to_0.4.2/patch.zip",
                        "sha256": "a" * 64,
                        "size": 123,
                        "base_manifest_sha256": "b" * 64,
                    }
                ],
                "min_incremental_version": "0.4.1",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(app, "static_folder", str(static_root))

    payload = app.test_client().get("/api/app/update?current_version=0.4.1&variant=C").get_json()

    assert payload["latest_version"] == "0.4.2"
    assert payload["update_mode"] == "incremental"
    assert payload["incremental_available"] is True
    assert payload["patches"][0]["patch_url"].endswith("updates/C/0.4.1_to_0.4.2/patch.zip")


def test_app_update_manifest_does_not_return_incremental_for_non_c_variant(monkeypatch, tmp_path):
    app = _build_test_app(monkeypatch, tmp_path)

    payload = app.test_client().get("/api/app/update?current_version=0.4.1&variant=B").get_json()

    assert payload["update_mode"] == "installer"
    assert payload["incremental_available"] is False
    assert payload["patches"] == []


def test_normal_portal_user_cannot_edit_user_documentation(monkeypatch, tmp_path):
    app = _build_test_app(monkeypatch, tmp_path)
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["portal_username"] = "alice"
        sess["portal_session_token"] = "token-user"
        sess["portal_is_admin"] = False

    resp = client.post("/docs", data={"document": "# Should not save"}, follow_redirects=False)

    assert resp.status_code == 302
    assert "/login" in str(resp.headers.get("Location", ""))


def test_portal_register_returns_upstream_error(monkeypatch, tmp_path):
    app = _build_test_app(monkeypatch, tmp_path)
    from slicead.infrastructure.admin_portal import app as admin_portal_app

    def _fake_sync_api_post(path, payload):
        assert path == "/api/auth/register"
        return 409, {"message": "exists"}

    monkeypatch.setattr(admin_portal_app, "_sync_api_post", _fake_sync_api_post)

    # Mock verification code check
    import time
    from slicead.infrastructure.admin_portal import app as admin_portal_app
    admin_portal_app.VERIFICATION_CODES["alice@example.com"] = {"code": "123456", "timestamp": time.time()}

    client = app.test_client()
    resp = client.post(
        "/api/portal/register",
        data=json.dumps({
            "username": "alice", 
            "password": "secret123", 
            "email": "alice@example.com",
            "verify_code": "123456"
        }),
        content_type="application/json",
    )
    payload = resp.get_json()
    assert payload["ok"] is False
    assert payload["message"] == "exists"


def test_portal_profile_and_change_password_pages(monkeypatch, tmp_path):
    app = _build_test_app(monkeypatch, tmp_path)
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["portal_username"] = "alice"
        sess["portal_is_admin"] = False

    profile = client.get("/profile")
    change_password = client.get("/change-password")

    assert profile.status_code == 200
    assert "个人信息" in profile.get_data(as_text=True)
    assert "免费账号" in profile.get_data(as_text=True)
    assert change_password.status_code == 200
    assert "修改密码" in change_password.get_data(as_text=True)
    assert 'aria-label="返回 Slicead 主页"' in change_password.get_data(as_text=True)
    assert 'href="/"' in change_password.get_data(as_text=True)


def test_portal_login_stores_membership_status(monkeypatch, tmp_path):
    app = _build_test_app(monkeypatch, tmp_path)

    def _fake_sync_api_post(path, payload):
        assert path == "/api/auth/login"
        return 200, {
            "session_token": "token-member",
            "membership_status": "member",
            "is_member": True,
            "cloud_quota_bytes": 200 * 1024 * 1024,
        }

    monkeypatch.setattr(admin_portal_app, "_sync_api_post", _fake_sync_api_post)

    client = app.test_client()
    resp = client.post(
        "/api/portal/login",
        data=json.dumps({"username": "alice", "password": "secret123"}),
        content_type="application/json",
    )
    payload = resp.get_json()
    subscription = client.get("/subscription")

    assert resp.status_code == 200
    assert payload["is_member"] is True
    assert payload["cloud_quota_bytes"] == 200 * 1024 * 1024
    assert "会员" in subscription.get_data(as_text=True)


def test_portal_reading_data_requires_login(monkeypatch, tmp_path):
    app = _build_test_app(monkeypatch, tmp_path)
    client = app.test_client()

    resp = client.get("/api/portal/reading-data")
    payload = resp.get_json()

    assert resp.status_code == 401
    assert payload["ok"] is False


def test_portal_reading_data_success(monkeypatch, tmp_path):
    app = _build_test_app(monkeypatch, tmp_path)

    def _fake_sync_api_request(path, method, payload=None, bearer_token=None):
        assert path == "/api/sync/fetch"
        assert method == "POST"
        assert bearer_token == "token-user"
        return 200, {
            "entries": {
                "book-1": {
                    "version": 1,
                    "updated_at": 1.0,
                    "data": {
                        "book.title": "Python Guide",
                        "book.last_page": 50,
                        "book.total_pages": 100,
                    },
                },
                "book-2": {
                    "version": 1,
                    "updated_at": 1.0,
                    "data": {
                        "book.title": "Qt Practice",
                        "book.last_page": 10,
                        "book.total_pages": 200,
                    },
                },
            }
        }

    monkeypatch.setattr(admin_portal_app, "_sync_api_request", _fake_sync_api_request)

    client = app.test_client()
    with client.session_transaction() as sess:
        sess["portal_username"] = "alice"
        sess["portal_session_token"] = "token-user"
        sess["portal_is_admin"] = False

    resp = client.get("/api/portal/reading-data")
    payload = resp.get_json()

    assert resp.status_code == 200
    assert payload["ok"] is True
    assert payload["dashboard"]["summary"]["total_books"] == 2
    assert payload["dashboard"]["summary"]["pages_read"] == 60


def test_admin_users_sync_visualization(monkeypatch, tmp_path):
    app = _build_test_app(monkeypatch, tmp_path)

    monkeypatch.setattr(
        admin_portal_app,
        "_collect_sync_snapshot",
        lambda: (
            {
                "alice": {
                    "sync_item_count": 2,
                    "book_count": 1,
                    "pages_read": 42,
                    "last_activity_at": 1710000000.0,
                    "search_blob": "alice Python Guide",
                    "settings_data": {"theme": "dark"},
                    "book_details": {
                        "book-1": {
                            "title": "Python Guide",
                            "last_page": 42,
                            "total_pages": 100,
                            "progress_percent": 42.0,
                            "updated_at": 1710000000.0,
                            "data": {
                                "book.title": "Python Guide",
                                "book.last_page": 42,
                                "book.total_pages": 100,
                            },
                        }
                    },
                }
            },
            "PostgreSQL: test",
        ),
    )

    client = app.test_client()
    with client.session_transaction() as sess:
        sess["admin_authenticated"] = True
        sess["admin_username"] = "3219697145"

    resp = client.get("/admin/users")
    html = resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert "同步用户视图" in html
    assert "书籍同步明细（结构化展示）" in html
    assert "Python Guide" in html
    assert "theme" in html
