# Furnace: Discover and Fetch (bronze). Host Python, not containerized.
PROJECT_NAME := $(notdir $(CURDIR))
SHELL := /bin/bash
PYTHON := $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)
RUFF := $(firstword $(wildcard ../.tools/bin/ruff) $(shell command -v ruff 2>/dev/null))

.PHONY: help build rebuild up down clean test lint format pilot discover fetch-due status

help:
	@echo "make build    - create .venv and install requirements"
	@echo "make test     - run the tests (no network, no services)"
	@echo "make lint     - ruff check"
	@echo "make format   - ruff fix and format"
	@echo "make discover VENDOR=costco         - sitemaps -> catalog"
	@echo "make fetch-due VENDOR=costco [LIMIT=n] - due product pages -> bronze"
	@echo "make status VENDOR=costco           - what the catalog holds"
	@echo "make pilot    - fetcher pilot over testdata URLs (spends Zyte credit)"

build: .venv/.installed
.venv/.installed: requirements.txt
	python3.11 -m venv .venv
	.venv/bin/pip install -q -r requirements.txt
	touch $@

rebuild:
	rm -rf .venv && $(MAKE) build

# Not a container: up and down are no-ops so the root Makefile's loops work
up down:
	@true

clean:
	find . -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true

test: build
	$(PYTHON) -m pytest -q

lint:
	@test -n "$(RUFF)" || (echo "ruff not found: run 'make tools' in the root repo" && exit 1)
	$(RUFF) check . && $(RUFF) format --check .

format:
	@test -n "$(RUFF)" || (echo "ruff not found: run 'make tools' in the root repo" && exit 1)
	$(RUFF) check --fix . && $(RUFF) format .

pilot: build
	$(PYTHON) -m scripts.pilot $(ARGS)

VENDOR ?= costco
discover: build
	$(PYTHON) -m furnace discover --vendor $(VENDOR)

fetch-due: build
	$(PYTHON) -m furnace fetch --vendor $(VENDOR) --due $(if $(LIMIT),--limit $(LIMIT))

status: build
	$(PYTHON) -m furnace status --vendor $(VENDOR)
