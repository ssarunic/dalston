# Contributing to Dalston

## Development Setup

```bash
# Clone the repo
git clone https://github.com/ssarunic/dalston.git
cd dalston

# Create virtual environment
python -m venv .venv
source .venv/bin/activate

# Install with dev dependencies
pip install -e ".[gateway,orchestrator,dev]"

# Install pre-commit hooks
pre-commit install

# Start Redis for tests
docker run -d -p 6379:6379 redis:7-alpine
```

## Before Submitting

1. **Run tests**: `pytest`
2. **Run linter**: `ruff check .`
3. **Format code**: `ruff format .`

Pre-commit hooks will run automatically on `git commit`.

## Web Console Tests

Run Playwright tests:

```bash
npx playwright test tests/web
```

By default tests target `http://localhost:8000`. Override with:

```bash
PLAYWRIGHT_BASE_URL=http://localhost:3000 npx playwright test tests/web
```

## Releasing

`dalston`, `dalston-sdk`, `dalston-cli` and `dalston-mcp` are released together with one
version, along with the `lite` Docker image.

1. Set the new version in `dalston/__init__.py`, `sdk/dalston_sdk/_version.py`,
   `cli/dalston_cli/__init__.py` and `mcp/dalston_mcp/__init__.py`, and in the
   `~=` pins in `cli/pyproject.toml` and `mcp/pyproject.toml`. `python scripts/check_versions.py` confirms they agree.
2. Add a section for the version to `CHANGELOG.md`, written for users.
3. Merge to `main`, then tag: `git tag v0.2.0 && git push origin v0.2.0`.

The tag starts `.github/workflows/release.yml`. It installs the built packages
into a clean environment on Linux and macOS and transcribes a real file,
does the same through the Docker image, and only then publishes to PyPI
(trusted publishing, no stored token), pushes the image and creates the GitHub
release from the changelog section. If a smoke job fails, nothing is published.

A release goes out about every two weeks if `main` is green, whether or not a
milestone finished.

## Pull Requests

- Create a branch from `main`
- Keep changes focused and atomic
- Update tests if adding new functionality
- Fill out the PR template

## Code Style

- Python 3.11+
- Formatted with [ruff](https://github.com/astral-sh/ruff)
- Type hints encouraged

## Questions?

Open an issue or start a discussion.
