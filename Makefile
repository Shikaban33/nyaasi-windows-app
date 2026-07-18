.PHONY: run run_ui sync setup build fix clean

run:
	uv run python -m project.app
run_ui:
	uv run python -m project.gui.gui
sync:
	uv sync

setup:
	uv init --bare --name project
	uv add requests
	uv sync
	uv cache clean

build:
	uv run python build_exe.py

fix:
	@echo "Installing ruff formatter..."
	uv add --dev ruff || true
	@echo "Formatting code..."
	uv run ruff format project/
	@echo "Sorting imports..."
	uv run ruff check --select I --fix project/
	@echo "Done! Code is beautified ✨"

clean:
	@echo "Cleaning build artifacts..."
	uv cache clean
	rm -rf build/ dist/ *.spec __pycache__/ .pytest_cache/
	find project -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	@echo "Clean! 🧹"
