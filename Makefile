VENV := .venv
PY := $(VENV)/bin/python
PIP := $(VENV)/bin/pip
PYTHON ?= python3

.PHONY: help setup check lint test fmt tree clean

help:
	@echo "setup   — venv и зависимости разработки"
	@echo "check   — ruff + pytest"
	@echo "lint    — только ruff"
	@echo "test    — только pytest"
	@echo "fmt     — ruff format"
	@echo "tree    — структура проекта"
	@echo "clean   — убрать кэши и артефакты"

setup: $(VENV)/bin/activate

$(VENV)/bin/activate: pyproject.toml
	$(PYTHON) -m venv $(VENV)
	$(PIP) install --upgrade pip
	$(PIP) install -e ".[dev]"
	@touch $(VENV)/bin/activate

check: lint test

lint:
	@test -x $(VENV)/bin/ruff || { echo "нет ruff: сначала make setup"; exit 1; }
	$(VENV)/bin/ruff check src tests

test:
	@test -x $(VENV)/bin/pytest || { echo "нет pytest: сначала make setup"; exit 1; }
	$(VENV)/bin/pytest -q

fmt:
	$(VENV)/bin/ruff format src tests

tree:
	@find . -maxdepth 3 -not -path './.git*' -not -path './.venv*' -not -path './build*' \
		-not -path '*__pycache__*' -not -path './.ruff_cache*' -not -path './.pytest_cache*' | sort

clean:
	rm -rf .pytest_cache .ruff_cache
	find . -name '__pycache__' -type d -not -path './.venv/*' -exec rm -rf {} +
