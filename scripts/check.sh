#!/bin/sh
# Run the validation gate on the working tree.
#
# The gate checks that the lock is current, installs the environment from
# the lock, runs the pre-commit hooks over every file, runs the tests, and
# audits the locked dependencies. Developers, CI, and history rewrites run
# this script, so that they apply the same checks.
set -eu

cd "$(dirname "$0")/.."

uv lock --check
uv sync --locked
.venv/bin/python -m pre_commit run --all-files --show-diff-on-failure
.venv/bin/python -m pytest

requirements=$(mktemp)
trap 'rm -f "$requirements"' EXIT
uv export --locked --all-extras --all-groups --no-emit-project \
    --output-file "$requirements" --quiet
.venv/bin/pip-audit --requirement "$requirements" --no-deps --disable-pip \
    --progress-spinner off
