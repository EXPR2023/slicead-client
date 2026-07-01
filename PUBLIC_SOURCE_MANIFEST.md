# Public Source Manifest

This repository was prepared as the public source tree for the Slicead desktop
client.

Included:

- `slicead/`: client application source and bundled client assets (see exclusions
  below).
- `main.py`: application entry point.
- `tools/installer/Slicead.spec`: PyInstaller build specification.
- `tools/installer/setup.iss`: Inno Setup installer script.
- `tools/scripts/export_public_client.ps1`: private-to-public export script.
- `tools/scripts/build_release_variants.ps1`: release variant build script.
- `tools/scripts/verify_install_manifest.ps1`: build output manifest checker.
- `requirements.txt` and `environments/`: dependency declarations.
- `tests/` and `pytest.ini`: client test suite and test configuration (sync and
  admin-portal tests excluded).
- `LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.md`, and `licenses/`: license
  materials.
- `docs/`: user, build, and compliance documentation relevant to the client.
- `libs_cuda/README_VERSION_MISMATCH.md`: CUDA runtime documentation only.

Excluded (proprietary / server-side 鈥?not part of the public client):

- AI/LLM core: `slicead/application/llm/`, `slicead/application/agent/`.
- Server admin portal: `slicead/infrastructure/admin_portal/`,
  `slicead/assets/admin_portal/`.
- Sync client: `slicead/application/sync/`,
  `slicead/infrastructure/sync_http_adapter.py`,
  `slicead/ui/sync_account_dialog.py`.
- Server backend, migrations, CI/CD scripts, MCP server, and internal runbooks
  are not exported because the whitelist never copies them.
- Build outputs: `build/`, `dist/`, `Output/`.
- Runtime logs, caches, local app data, and temporary test artifacts.
- Private/local secret overrides such as `local_cd_pipeline.local.ps1`.
- Local virtual environments and machine-specific configuration.

Before publishing a remote repository, run a final review for secrets and
asset provenance.
