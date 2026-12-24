#!/usr/bin/env bash
set -euo pipefail
python -m pip install -q -r requirements.txt
for provider in futu moomoo; do
  FUTU_PROVIDER="$provider" python -m unittest -v test_service test_provider
  FUTU_PROVIDER="$provider" python smoke.py
done
