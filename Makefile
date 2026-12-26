export DATABASE_URL ?= postgresql://resolve:resolve@localhost:5432/resolve
MODEL ?= claude-sonnet-5-6
# Load .env if it exists, so ANTHROPIC_API_KEY reaches the evals.
-include .env
export

.PHONY: up demo setup test eval-baseline eval-retrieval eval redteam load crash
up:             ## start everything at http://localhost:8000
	docker compose up --build -d
demo:           ## add a demo shop and sample tickets
	docker compose exec api python -m evals.seed_demo
setup:          ## local Python and the test database
	pip install -e "backend[dev]"
	docker compose up -d --wait db
	docker compose exec db createdb -U resolve resolve_test || true
test:
	ruff check . && cd backend && python -m pytest -q
eval-baseline:
	python -m evals.run --provider baseline --split test
eval-retrieval:
	python -m evals.retrieval
eval:           ## costs money: 70 tickets x 3 on the Claude API
	python -m evals.run --provider claude --model $(MODEL) --split test --repeat 3
redteam:
	python -m evals.redteam
	python -m evals.redteam --no-policy
load:
	python -m loadtest.run
crash:
	python -m loadtest.run --kill-every 2
