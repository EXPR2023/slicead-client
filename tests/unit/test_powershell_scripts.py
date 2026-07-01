from pathlib import Path
import shutil
import subprocess

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]


def test_local_cd_pipeline_script_parses():
    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if not powershell:
        pytest.skip("PowerShell is not available")

    script_path = REPO_ROOT / "docs" / "scripts" / "local_cd_pipeline.ps1"
    script_literal = str(script_path).replace("'", "''")
    command = rf"""
$errors = $null
$tokens = $null
$scriptPath = '{script_literal}'
[System.Management.Automation.Language.Parser]::ParseFile($scriptPath, [ref]$tokens, [ref]$errors) > $null
if ($errors) {{
    $errors | ForEach-Object {{
        Write-Output ('{{0}}:{{1}} {{2}}' -f $_.Extent.StartLineNumber, $_.Extent.StartColumnNumber, $_.Message)
    }}
    exit 1
}}
Write-Output 'Parse OK'
"""

    result = subprocess.run(
        [powershell, "-NoProfile", "-Command", command],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stdout + result.stderr


def test_local_cd_pipeline_prompts_for_variant_when_not_bound():
    script_path = REPO_ROOT / "docs" / "scripts" / "local_cd_pipeline.ps1"
    content = script_path.read_text(encoding="utf-8")

    assert 'PSBoundParameters.ContainsKey("Variant")' in content
    assert "Select build variant (A / B / C / ALL)" in content
    assert "Read-Host" in content


def test_local_cd_pipeline_local_secret_file_is_ignored_and_loaded():
    script_path = REPO_ROOT / "docs" / "scripts" / "local_cd_pipeline.ps1"
    gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    content = script_path.read_text(encoding="utf-8")

    assert "local_cd_pipeline.local.ps1" in content
    assert ". $localConfigPath" in content
    assert "tools/scripts/local_cd_pipeline.local.ps1" in gitignore


def test_local_cd_pipeline_can_skip_build_for_release_upload_smoke_test():
    script_path = REPO_ROOT / "docs" / "scripts" / "local_cd_pipeline.ps1"
    content = script_path.read_text(encoding="utf-8")

    assert "[switch]$SkipBuild" in content
    assert "Build skipped. Existing Output assets will be used." in content


def test_local_cd_pipeline_syncs_source_version_before_build():
    script_path = REPO_ROOT / "docs" / "scripts" / "local_cd_pipeline.ps1"
    content = script_path.read_text(encoding="utf-8")

    assert "function Get-SourceAppVersion" in content
    assert "function Sync-SourceReleaseVersion" in content
    assert "APP_VERSION" in content
    assert "MyAppVersion" in content
    assert "SkipBuild was requested, but InstallerVersion" in content
    assert content.index("Sync-SourceReleaseVersion -ProjectRoot") < content.index("== Building release variant(s): $Variant ==")


def test_local_cd_pipeline_supports_draft_and_prerelease_uploads():
    script_path = REPO_ROOT / "docs" / "scripts" / "local_cd_pipeline.ps1"
    content = script_path.read_text(encoding="utf-8")

    assert "[switch]$DraftRelease" in content
    assert "[switch]$Prerelease" in content
    assert '$ghArgs += "--draft"' in content
    assert '$ghArgs += "--prerelease"' in content


def test_local_cd_pipeline_syncs_and_pushes_public_repo_optionally():
    script_path = REPO_ROOT / "docs" / "scripts" / "local_cd_pipeline.ps1"
    content = script_path.read_text(encoding="utf-8")

    assert "[switch]$SyncPublicRepo" in content
    assert "[switch]$PushPublicRepo" in content
    assert "[switch]$SkipPublicRepoTests" in content
    assert "export_public_client.ps1" in content
    assert "Invoke-PublicRepoPush" in content


def test_local_cd_pipeline_publishes_release_to_public_repo():
    script_path = REPO_ROOT / "docs" / "scripts" / "local_cd_pipeline.ps1"
    content = script_path.read_text(encoding="utf-8")

    assert '[string]$ReleaseRepo = "EXPR2023/slicead-client"' in content
    assert '$ghArgs += "--repo"' in content
    assert "$ghArgs += $ReleaseRepo" in content


def test_local_cd_pipeline_uploads_only_windows_c_installer_to_portal():
    script_path = REPO_ROOT / "docs" / "scripts" / "local_cd_pipeline.ps1"
    content = script_path.read_text(encoding="utf-8")

    assert "[string]$PortalDownloadsRelativeDir" in content
    assert "[string]$PortalUpdatesRelativeDir" in content
    assert '[string]$PortalInstallerRemoteName = ""' in content
    assert "[switch]$SkipPortalInstallerUpload" in content
    assert 'Get-ChildItem -Path $OutputDir -Filter "*-C.exe"' in content
    assert "& scp $portalInstaller.FullName" in content
    assert "$resolvedPortalInstallerRemoteName" in content
    assert "tools\\generate_update_artifacts.py" in content
    assert "--variant C --retention 3" in content
    assert "PORTAL_INSTALLER_ORIGINAL_NAME" in content
    assert "== Publishing portal Windows C installer ==" in content


def test_local_cd_pipeline_does_not_prompt_release_when_upload_is_skipped():
    script_path = REPO_ROOT / "docs" / "scripts" / "local_cd_pipeline.ps1"
    content = script_path.read_text(encoding="utf-8")

    assert "if (-not $SkipReleaseUpload)" in content
    assert content.index("if (-not $SkipReleaseUpload)") < content.index("Enter release tag")
