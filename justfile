set shell := ["zsh", "-cu"]

deploy target:
	@if [ "{{target}}" != "frontend" ]; then \
		echo "Invalid target: {{target}}"; \
		exit 2; \
	fi

	npm --prefix frontend run build
	npx wrangler pages deploy frontend/dist --project-name vouch-ai
