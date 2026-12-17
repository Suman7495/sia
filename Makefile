.PHONY: verify features status bench install dev-install install-latest lock upgrade format lint typecheck test check app app-test app-release dev

# Install the exact versions in requirements.lock (what CI and the tests use).
install:
	pip install -r requirements.lock
	pip install --no-deps -e .

# Development install: the above, plus Ollama and the default model (macOS; CI uses `install`).
# No login job and no app: `make dev` runs those from this checkout.
dev-install: install
	sia setup --no-service --no-app

# Install the newest versions pyproject.toml allows, ignoring the lock.
install-latest:
	pip install -e ".[dev]"

# Re-resolve requirements.lock, keeping the versions it already pins.
lock:
	uv pip compile pyproject.toml --extra dev --universal --python-version 3.11 \
		--output-file requirements.lock

# Re-resolve requirements.lock to the newest allowed versions, then run `make check`.
upgrade:
	uv pip compile pyproject.toml --extra dev --universal --python-version 3.11 \
		--upgrade --output-file requirements.lock

format:
	ruff format src tests bench
	ruff check --fix src tests bench

lint:
	ruff format --check src tests bench
	ruff check src tests bench

typecheck:
	mypy

test:
	pytest -q

# One test group per README feature (they also run in `make test`): which feature is not working?
features:
	pytest tests/features -q

# Everything that proves the features work before a release: the live tier (the real local model
# and web: needs Ollama, a few minutes) and the Mac app's own tests. Never part of CI.
# Where Sia stands: the newest saved bench runs (python -m bench --repeat 5 makes them).
status:
	python -m bench.status

# Five repeated runs of SiaBench on the default model (slow: minutes per run).
bench:
	python -m bench --repeat 5

verify:
	pytest tests/features -q -m live -o addopts="-ra --strict-markers --strict-config" \
		-o faulthandler_timeout=1500
	$(MAKE) app-test

check: lint typecheck test

# Run this checkout's server and app side by side with the installed ones: make dev
# (extra app arguments: make dev ARGS="--snapshot /tmp/box.png")
dev:
	@scripts/dev.sh $(ARGS)

# The macOS app (Swift). Needs the Command Line Tools: xcode-select --install
app:
	app/scripts/build_app.sh

app-test:
	cd app && swift test

# The files a release publishes, which `sia setup` downloads: the zipped app and its checksum.
app-release: app
	cd app/build && rm -f Sia.app.zip Sia.app.zip.sha256 \
		&& ditto -c -k --keepParent Sia.app Sia.app.zip \
		&& shasum -a 256 Sia.app.zip > Sia.app.zip.sha256

