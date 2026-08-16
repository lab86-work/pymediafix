# Makefile for pymediafix

.PHONY: help test lint format typecheck build install readme clean

help: ## Show available targets
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z_-]+:.*## / {printf "  make %-10s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

test: ## Run the test suite
	uv run pytest

lint: ## Lint with ruff
	uv run ruff check src

format: ## Format code with ruff
	uv run ruff format src

typecheck: ## Type-check with mypy
	uv run mypy

build: ## Build the package into dist/
	uv build

install: ## Install project and dev dependencies into the venv
	uv sync --extra dev

readme: ## Regenerate the Makefile command table in README.md
	uv run python scripts/update_readme.py

clean: ## Remove build artifacts and caches
	rm -rf dist build .pytest_cache .ruff_cache .mypy_cache
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
