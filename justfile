@default:
    just --list

sync:
    uv sync --dev

format:
    uv run ruff check --fix src tests
    uv run ruff format src tests

lint:
    uv run ruff check src tests
    uv run ruff format --check src tests

test:
    uv run pytest -v

check: lint test

build:
    uv build

install:
    uv tool install --editable --force .

uninstall:
    uv tool uninstall ghpr
