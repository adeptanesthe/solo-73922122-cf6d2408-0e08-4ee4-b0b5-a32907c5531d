.PHONY: help install dev test up down logs example example-py clean

PY ?= python3

help: ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

install: ## Install runtime dependencies
	$(PY) -m pip install -r requirements.txt

dev: ## Install test/dev dependencies
	$(PY) -m pip install -r requirements-dev.txt

test: ## Run the self-test suite
	PYTHONPATH=. $(PY) -m pytest

local: ## Run the API locally on http://127.0.0.1:8000
	$(PY) -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

up: ## Build and start via Docker Compose
	docker compose up --build -d
	@echo "API:  http://127.0.0.1:8000/docs"

down: ## Stop Docker Compose stack
	docker compose down

logs: ## Tail Compose logs
	docker compose logs -f

example: ## Call the API with curl + examples/request.json
	bash examples/call_api.sh

example-py: ## Call the API with the stdlib Python example and self-checks
	$(PY) examples/call_api.py

clean: ## Remove caches
	rm -rf .pytest_cache **/__pycache__ __pycache__
