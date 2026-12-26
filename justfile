set shell := ["zsh", "-cu"]

format:
  uv run --locked ruff check --fix .
  uv run --locked ruff format .

lint:
  uv run --locked ruff check .
  uv run --locked ruff format --check .
  uv run --locked flake8 --require-plugins flake8-sections --select=SCT --extend-exclude=.venv,build,dist

typecheck:
  uv run --locked ty check

dependencies:
  uv lock --check
  uv run --locked deptry . --known-first-party vouch --extend-exclude readme-assets --per-rule-ignores 'DEP002=python-multipart|uvicorn|torch|torchvision'

security:
  uv audit

test:
  uv run --locked pytest

deadcode:
  uv run --locked skylos . --confidence 90

diagnostics:
  uv run --locked skylos . -a

ci:
  act pull_request

review base="main":
  coderabbit review --committed --base {{base}} --agent --gate major

review-local:
  coderabbit review --uncommitted --include-untracked --agent

check: lint typecheck

verify: check dependencies test security

ready base="main":
  test -z "$(git status --porcelain)"
  just ci
  just review {{base}}

deploy target:
	@if [ "{{target}}" != "frontend" ]; then \
		echo "Invalid target: {{target}}"; \
		exit 2; \
	fi

	npm --prefix frontend run build
	npx wrangler pages deploy frontend/dist --project-name vouch-ai
