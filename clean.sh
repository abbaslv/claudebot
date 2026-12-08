#!/usr/bin/env bash
set -euo pipefail

rm -rf .mypy_cache .pytest_cache .ruff_cache .coverage htmlcov dist build ./*.egg-info
