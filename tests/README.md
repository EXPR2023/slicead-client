# Test Layout

This repository follows a layered test layout:

- `tests/unit/`: fast isolated tests for domain, data, application, and infrastructure logic.
- `tests/integration/`: cross-component tests that touch real file I/O or service boundaries.
- `tests/ui/`: smoke and workflow tests for Qt UI behavior.
- `tests/fixtures/`: reusable input/output fixtures for tests.

Current bootstrap focuses on `tests/unit/` first.
