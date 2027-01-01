# Esto es para ejecutar fases del proyecto (Deploy, test y demás) de forma sencilla

.PHONY: help test infra-data up deploy seed simulate rebuild-lake query demo-user demo-maintenance demo-relocation demo-dashboard demo-failure stop

.DEFAULT_GOAL := help

help:
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | sed 's/:.*## /\t/'

test: ## Tests sin AWS (cada batería por separado)
	@PYTHON=$$([ -x .venv/bin/python ] && echo .venv/bin/python || echo python) tools/ci/run_tests.sh

infra-data: ## Stack persistente (DynamoDB, SNS, SQS, S3, SSM)
	@echo "TODO: infra-data"

up: ## Entorno local contra la cuenta personal
	@echo "TODO: up"

deploy: ## ECR + stack compute + Lambdas
	@echo "TODO: deploy"

seed: ## Semillas: zonas, flota, usuarios
	@echo "TODO: seed"

simulate: ## Simulador de eventos
	@echo "TODO: simulate"

rebuild-lake: ## Regenera trusted/curated/datamarts desde raw/
	@echo "TODO: rebuild-lake"

query: ## DuckDB contra curated/
	@echo "TODO: query"

demo-user: ## demo-user
	@echo "TODO: demo-user"

demo-maintenance: ## demo-maintenance
	@echo "TODO: demo-maintenance"

demo-relocation: ## demo-relocation
	@echo "TODO: demo-relocation"

demo-dashboard: ## demo-dashboard
	@echo "TODO: demo-dashboard"

demo-failure: ## demo-failure
	@echo "TODO: demo-failure"

stop: ## Destruye compute; data se conserva
	@echo "TODO: stop"

