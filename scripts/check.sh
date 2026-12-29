#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
trap 'echo "::error::Check failed at scripts/check.sh line $LINENO"' ERR
python scripts/check_public.py
python -m compileall -q scripts gateway tools
check_home="$(mktemp -d)"
trap 'rm -rf -- "$check_home"' EXIT
HOME="$check_home" python -m unittest discover -s gateway
python -m unittest discover -s tests
