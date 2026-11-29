.PHONY: build frontend sync test dev run clean

UV ?= uv

sync:
	$(UV) sync --python 3.12 --extra dev

frontend:
	cd web && npm run build

build: sync frontend

test:
	.venv/bin/pytest -v

dev:
	@echo "Run these in two terminals:"
	@echo "  .venv/bin/data777 serve --data-dir ./devdata --port 8777"
	@echo "  cd web && npm run dev"

run: build
	.venv/bin/data777 serve --data-dir ./devdata --port 8777

clean:
	rm -rf .venv .pytest_cache web/node_modules src/data777/webdist/assets
