.PHONY: help setup run run_ui sync build fix clean

help:
	@echo "Available commands:"
	@echo "  make setup   - First-time setup: installs Python (if needed) and all dependencies"
	@echo "  make run     - Launch the app"
	@echo "  make sync    - Update dependencies after pulling new changes"
	@echo "  make build   - Build the standalone .exe into dist/"
	@echo "  make fix     - Format code and sort imports with ruff"
	@echo "  make clean   - Remove build artifacts"

setup:
	@uv --version || (echo "" && \
		echo "uv is not installed. Install it by running this in PowerShell:" && \
		echo "  powershell -ExecutionPolicy ByPass -c \"irm https://astral.sh/uv/install.ps1 | iex\"" && \
		echo "Then restart your terminal and run 'make setup' again." && \
		echo "More info: https://docs.astral.sh/uv/getting-started/installation/" && \
		exit 1)
	uv sync
	@echo ""
	@echo "Setup complete! Start the app with: make run"

run:
	uv run python -m project.gui.gui

run_ui: run

sync:
	uv sync

build:
	uv run python build_exe.py

fix:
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
