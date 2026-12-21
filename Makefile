.PHONY: help setup run run_ui sync engine build build_apk version release fix clean test test_slow

help:
	@echo "Available commands:"
	@echo "  make setup   - First-time setup: installs Python (if needed) and all dependencies"
	@echo "  make run     - Launch the app"
	@echo "  make sync    - Update dependencies after pulling new changes"
	@echo "  make engine  - Download the torrent engine (project-packages) into vendor/"
	@echo "  make build   - Build the standalone .exe into dist/"
	@echo "  make build_apk - Build the Android release APKs (signed with the release key)"
	@echo "  make version - Show the version builds get (from git tags vX.Y.Z)"
	@echo "  make release - Publish the GitHub release (exe + APKs) for the current tag"
	@echo "  make fix     - Format code and sort imports with ruff"
	@echo "  make test    - Run the fast test suite (NYAATORRENT_SLOW=1 for integration tests)"
	@echo "  make clean   - Remove build artifacts"

setup:
	@uv --version || (echo "" && \
		echo "uv is not installed. Install it by running this in PowerShell:" && \
		echo "  powershell -ExecutionPolicy ByPass -c \"irm https://astral.sh/uv/install.ps1 | iex\"" && \
		echo "Then restart your terminal and run 'make setup' again." && \
		echo "More info: https://docs.astral.sh/uv/getting-started/installation/" && \
		exit 1)
	uv sync
	uv run --no-sync python scripts/fetch_engine.py
	@echo ""
	@echo "Setup complete! Start the app with: make run"

run:
	uv run nyaatorrent

run_ui: run

sync:
	uv sync

engine:
	uv run --no-sync python scripts/fetch_engine.py

build: engine
	uv run python scripts/build_exe.py

build_apk:
	cd nyaaandroidtorrent && ./gradlew assembleRelease
	@echo "APKs in nyaaandroidtorrent/app/build/outputs/apk/release/"

version:
	@uv run --no-sync versioning version

# The versioning package (project-packages) checks the tag, the versions and the
# APK keys, then publishes; the exe goes up as NyaaTorrent.exe (always the latest)
release:
	uv run --no-sync versioning publish --checksums \
		--asset "dist/NyaaTorrent_V$$(uv run --no-sync versioning version).exe=NyaaTorrent.exe" \
		--apk-dir nyaaandroidtorrent/app/build/outputs/apk/release \
		--apk-glob "NyaaTorrent-*-release.apk"

test:
	uv run --no-sync python -m unittest discover -s tests -v

test_slow:
	NYAATORRENT_SLOW=1 uv run --no-sync python -m unittest discover -s tests -v

fix:
	@echo "Formatting code..."
	uv run ruff format .
	@echo "Sorting imports..."
	uv run ruff check --select I --fix .
	@echo "Done! Code is beautified ✨"

clean:
	@echo "Cleaning build artifacts..."
	uv cache clean
	rm -rf build/ dist/ *.spec __pycache__/ .pytest_cache/
	find nyaatorrent scripts -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	@echo "Clean! 🧹"
