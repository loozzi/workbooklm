# WorkbookLM developer commands. Run `make` for the list.
#
# Everything Python lives in src/ — that is where pyproject.toml and the uv venv
# are — so recipes that touch Python cd there first. The compose file lives in
# docker/ and reads the same src/.env the application reads.

SHELL := bash
.SHELLFLAGS := -eu -o pipefail -c

ENV_FILE := src/.env
ENV_EXAMPLE := src/.env.example
COMPOSE := docker compose --env-file $(ENV_FILE) -f docker/docker-compose-dev.yaml

API_HOST ?= 127.0.0.1
API_PORT ?= 8000

.DEFAULT_GOAL := help

.PHONY: help up down restart ps logs migrate revision test lint api clean nuke env sync

help: ## Show this help
	@echo "WorkbookLM — make targets"
	@echo
	@grep -hE '^[a-z][a-zA-Z_-]*:.*## ' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*## "}; {printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'
	@echo
	@echo "Cold start from a fresh clone: make up && make migrate && make test"

# A file target with no prerequisites is built only when the file is missing, which
# is exactly the guarantee wanted here: a developer's .env is never overwritten.
$(ENV_FILE):
	@cp $(ENV_EXAMPLE) $@
	@echo "created $@ from $(ENV_EXAMPLE) — edit it if you need non-default ports or keys"

env: $(ENV_FILE) ## Create src/.env from the example (never overwrites)

sync: ## Install Python dependencies into src/.venv
	@command -v uv >/dev/null || { \
		echo "uv is not installed: https://docs.astral.sh/uv/getting-started/installation/"; \
		exit 1; }
	cd src && uv sync --all-groups

up: $(ENV_FILE) sync ## Start Postgres, Redis, Qdrant, MinIO — waits until all are healthy
	@command -v docker >/dev/null || { echo "docker is not installed"; exit 1; }
	$(COMPOSE) up -d --wait

down: $(ENV_FILE) ## Stop the containers (data in the volumes survives)
	$(COMPOSE) down

restart: $(ENV_FILE) ## Restart containers, or one: make restart svc=qdrant
	$(COMPOSE) restart $(svc)

ps: $(ENV_FILE) ## Show container status
	$(COMPOSE) ps

logs: $(ENV_FILE) ## Follow logs, or one service: make logs svc=minio
	$(COMPOSE) logs -f --tail=100 $(svc)

migrate: ## Apply migrations (alembic upgrade head)
	cd src && uv run alembic upgrade head

revision: ## Autogenerate a migration: make revision name=add_notebooks
	@[ -n "$(name)" ] || { echo "usage: make revision name=<slug>"; exit 1; }
	cd src && uv run alembic revision --autogenerate -m "$(name)"

test: ## Run the test suite (integration tests skip when the stack is down)
	cd src && uv run pytest

lint: ## Lint src/, tests/, eval/ and scripts/
	uv run --project src ruff check .

api: ## Run the API with reload: make api port=8080 host=0.0.0.0
	cd src && WORKBOOKLM_API_HOST=$(or $(host),$(API_HOST)) WORKBOOKLM_API_PORT=$(or $(port),$(API_PORT)) \
		uv run python main.py

worker: ## Run the ingestion worker: make worker port=8080 host=
	cd src && uv run arq workers.settings.WorkerSettings

clean: ## Delete caches (__pycache__, .pytest_cache, .ruff_cache)
	@find . -path ./src/.venv -prune -o -name __pycache__ -type d -print0 \
		| xargs -0 -r rm -rf
	@rm -rf src/.pytest_cache src/.ruff_cache .pytest_cache .ruff_cache
	@echo "caches removed"

nuke: $(ENV_FILE) ## Destroy containers AND volumes — deletes all local data
	@read -rp "This deletes local Postgres, Qdrant and MinIO data. Type 'yes' to continue: " reply; \
	[ "$$reply" = yes ] || { echo "aborted"; exit 1; }
	$(COMPOSE) down -v
