test:
	pytest -q

lint:
	ruff check app tests scripts

format:
	ruff format app tests scripts

icons:
	python scripts/gen_icons.py static/icons

run:
	DATA_DIR=./data python -m app.main

.PHONY: test lint format icons run
