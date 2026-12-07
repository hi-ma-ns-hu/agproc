.PHONY: install dev lint lint-fix format test harness eval typecheck

# install dependencies
install:
	pip install -r requirements.txt

# run the API locally with autoreload
dev:
	uvicorn app:app --port 5000 --reload

# check for lint errors
lint:
	ruff check .

# fix lint errors
lint-fix:
	ruff check . --fix

# auto-format the codebase
format:
	ruff format .

typecheck:
	pyright

# make test
# make test file=file_path
# make test file=file_path func=func_name
test:
ifdef func
ifndef file
	$(error set file=<path> when using func=<name>)
endif
	pytest "$(file)::$(func)"
else
	pytest $(file)
endif

# interactive keyboard mode - you type as the farmer
harness:
	python -m evals.harness

# replay the simulated-caller scenarios
# make eval scenario=<name> to run just one
eval:
ifdef scenario
	pytest tests/evals/scenarios.py -k "$(scenario)" -v -s
else
	pytest tests/evals/scenarios.py -v
endif
