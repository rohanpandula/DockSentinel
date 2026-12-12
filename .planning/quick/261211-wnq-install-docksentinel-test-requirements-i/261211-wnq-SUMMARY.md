---
status: complete
---

# Install DockSentinel test dependencies in CI

Commit `a09fbd9` installs `requirements-dev.txt` in the test job. That file includes the runtime requirements, pytest and its plugins.

A clean Python 3.12.12 environment passed all 244 tests with 89.27% coverage against the existing 80% threshold. `git diff --check` passed.
