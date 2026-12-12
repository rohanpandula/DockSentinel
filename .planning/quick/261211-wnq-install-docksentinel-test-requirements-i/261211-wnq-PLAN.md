# Install DockSentinel test dependencies in CI

1. In `.github/workflows/ci.yml`, install `requirements-dev.txt` with `python -m pip`. It includes the runtime requirements, pytest and its plugins.
2. In a clean Python 3.12 environment, install those requirements and run `TESTING=true START_COORDINATOR=false python -m pytest -q`. Confirm the suite passes with the existing 80% coverage threshold and run `git diff --check`.
