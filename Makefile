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

# `eval` is also the name of a directory here, so without .PHONY make would call the
# target up to date and run nothing. The same is true of any target named after a path.
.PHONY: help up down restart ps logs migrate revision test lint eval compare api worker web clean nuke env sync

help: ## Show this help
	@echo "WorkbookLM — make targets"
	@echo
	@grep -hE '^[a-z][a-zA-Z_-]*:.*## ' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*## "}; {printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'
	@echo
	@echo "Cold start from a fresh clone: make up && make migrate && make test"
	@echo "Traces: set WORKBOOKLM_TRACING__ENABLED=true in src/.env, then http://localhost:6006"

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

up: $(ENV_FILE) sync ## Start Postgres, Redis, Qdrant, MinIO, Phoenix — waits until all are healthy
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

# From the repo root, not src/: `eval/` sits beside src/ and `-m` resolves it from the
# working directory, while `--project src` is what supplies the venv. Needs Qdrant and
# the embedding provider up; the first run ingests the frozen corpus (minutes), later
# runs with the same chunking config reuse that collection (seconds).
eval: $(ENV_FILE) ## Score the eval dataset: make eval config=c.json out=r.json reingest=1
	uv run --project src python -m eval.run_eval \
		$(if $(config),--config $(config)) $(if $(out),--output $(out)) \
		$(if $(reingest),--reingest) $(if $(concurrency),--concurrency $(concurrency))

# Exit status is the gate verdict (0 pass, 1 a hard gate failed, 2 not comparable), so
# this target fails the build on a blocked change rather than printing a table nobody reads.
compare: ## Compare two eval result files: make compare base=baseline.json new=run.json
	@[ -n "$(base)" ] && [ -n "$(new)" ] || { \
		echo "usage: make compare base=<result.json> new=<result.json>"; exit 1; }
	uv run --project src python -m eval.compare $(base) $(new)

api: ## Run the API with reload: make api port=8080 host=0.0.0.0
	cd src && WORKBOOKLM_API_HOST=$(or $(host),$(API_HOST)) WORKBOOKLM_API_PORT=$(or $(port),$(API_PORT)) \
		uv run python main.py

worker: ## Run the ingestion worker: make worker port=8080 host=
	cd src && uv run arq workers.settings.WorkerSettings

web: ## Run the web mocktest UI (Next.js on http://localhost:3000)
	cd web && npm run dev -- -p 3000

clean: ## Delete caches (__pycache__, .pytest_cache, .ruff_cache)
	@find . -path ./src/.venv -prune -o -name __pycache__ -type d -print0 \
		| xargs -0 -r rm -rf
	@rm -rf src/.pytest_cache src/.ruff_cache .pytest_cache .ruff_cache
	@echo "caches removed"

nuke: $(ENV_FILE) ## Destroy containers AND volumes — deletes all local data
	@read -rp "This deletes local Postgres, Qdrant and MinIO data. Type 'yes' to continue: " reply; \
	[ "$$reply" = yes ] || { echo "aborted"; exit 1; }
	$(COMPOSE) down -v
