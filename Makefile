.DEFAULT_GOAL := help
COMPOSE := docker compose -f deploy/docker-compose.yml --env-file .env

.PHONY: help install test lint fmt migrate revision bot worker api probe up down logs ps

help: ## Show this help
	@grep -hE '^[a-z-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

install: ## Install the project with dev extras
	pip install -e ".[dev]"

test: ## Run the test suite
	pytest -q

lint: ## Lint
	ruff check .

fmt: ## Auto-fix lint findings
	ruff check --fix .

migrate: ## Apply migrations
	alembic upgrade head

revision: ## Autogenerate a migration: make revision m="add x"
	alembic revision --autogenerate -m "$(m)"

bot: ## Run the bot in long-polling mode
	python -m bot.main

worker: ## Run the scraper/matcher/notifier loop
	python -m workers.runner

api: ## Run the API with reload
	uvicorn app.main:app --reload

probe: ## Smoke-test BookMyShow: make probe url="https://in.bookmyshow.com/..."
	python -m scripts.probe --url "$(url)"

up: ## Start the docker stack
	$(COMPOSE) up -d --build

down: ## Stop the docker stack
	$(COMPOSE) down

logs: ## Tail logs
	$(COMPOSE) logs -f --tail=100

ps: ## Show service status
	$(COMPOSE) ps
