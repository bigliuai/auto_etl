# AutoETL — same targets on the laptop and on the GB10.
# The profile is the only thing that changes: PROFILE=mac (default) | gb10
#
# Day-of sequence on the Dell:   make setup && make check && make demo

PROFILE ?= $(shell [ "$$(uname -s)" = "Darwin" ] && echo mac || echo gb10)
PY      := .venv/bin/python
SEED    ?= 0
PIP     := .venv/bin/pip

.DEFAULT_GOAL := help
.PHONY: help setup check dev demo erd reset reset-data test vendor build-frontend

help:  ## Show this help
	@grep -hE '^[a-z-]+:.*?## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'
	@echo ""
	@echo "  profile: $(PROFILE)"

setup:  ## One-command install: deps, database, seed data, agent stack
	PROFILE=$(PROFILE) scripts/bootstrap.sh

check:  ## Preflight — verify this machine can actually run the demo
	PROFILE=$(PROFILE) scripts/preflight.sh

dev:  ## Run backend :8000 + frontend :3000
	PROFILE=$(PROFILE) scripts/dev.sh

demo:  ## End-to-end smoke test: demo file -> parquet, asserts the output
	$(PY) scripts/smoke_test.py

test:  ## Unit tests (agent bridge stubbed, no Docker needed)
	AUTOETL_AGENT_MODE=stub .venv/bin/pytest backend/tests -q

erd:  ## Regenerate docs/erd.md — the ER diagram, read out of schema.sql
	$(PY) scripts/erd.py

reset:  ## Wipe ALL runtime state incl. accounts, and re-seed. Safe to run mid-demo.
	rm -rf data/app.db data/app.db-wal data/app.db-shm
	rm -rf data/inbox/* data/runs/* data/samples/* data/proposals/*
	$(PY) scripts/init_db.py && $(PY) scripts/seed_demo.py

reset-data:  ## Wipe app data except users/sessions; use SEED=1 to re-seed
	$(PY) scripts/reset_data.py
	@[ "$(SEED)" = "0" ] || $(PY) scripts/seed_demo.py

vendor:  ## Pre-download aarch64 wheels into vendor/ so the GB10 install works offline
	scripts/vendor_deps.sh

build-frontend:  ## Build the SPA to frontend/dist so the GB10 needs no npm install
	npm --prefix frontend ci && npm --prefix frontend run build
