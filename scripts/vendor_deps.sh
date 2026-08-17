#!/usr/bin/env bash
# Pre-download Linux aarch64 wheels on the laptop so the GB10 install needs no PyPI.
# Venue wifi is the single most reliable point of failure at a hackathon.
#
# Run this BEFORE the event, commit vendor/wheels (or carry it on a USB stick);
# bootstrap.sh picks it up automatically and installs with --no-index.
set -euo pipefail

cd "$(dirname "$0")/.."
mkdir -p vendor/wheels

# Cross-platform download works because every pinned dep ships a prebuilt wheel;
# --only-binary=:all: makes a missing wheel an error here rather than a failed
# source build on the GB10.
.venv/bin/pip download \
  --dest vendor/wheels \
  --platform manylinux_2_28_aarch64 \
  --python-version 312 \
  --only-binary=:all: \
  -r backend/requirements.txt

echo ""
echo "✅ $(ls vendor/wheels | wc -l | tr -d ' ') wheels in vendor/wheels"
echo "   Also run 'make build-frontend' to ship frontend/dist and skip npm on the GB10."
