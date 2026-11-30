# Getting Started

[Home](../../README.md) · [Architecture](../architecture/README.md) · [Roadmap](../roadmap.md) · [Contributing](../../CONTRIBUTING.md)

The only runnable component is the foundation FastAPI API. It exposes `/health` and `/ready` and the generated OpenAPI interface at `/docs`. It does not provide ingestion, anomaly detection, WAF integration, or mitigation.

## Local setup

Requirements: Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/ErikaMendes89/mendes-shield.git
cd mendes-shield
uv sync --locked --dev
uv run uvicorn mendes_shield.main:app --reload
```

Open `http://127.0.0.1:8000/health`, `http://127.0.0.1:8000/ready`, or `http://127.0.0.1:8000/docs`.

## Docker

With Docker Compose installed:

```bash
docker compose up --build
```

The service binds to `127.0.0.1:8000` on the host.

The Docker build reads the committed `uv.lock`. It installs production wheels into
an isolated environment and builds the project wheel offline using the locked
`build` group. Only the application environment is copied into the runtime image.
The Docker context and wheel use explicit file allowlists. When adding an application
module or resource, add its exact path to `.dockerignore` and the Hatchling wheel
configuration, then extend the synthetic-file container regression test.

To update either build input, inspect the publisher's image index for the intended
tag. Check that it includes the Linux architectures you deploy.

```bash
docker buildx imagetools inspect docker.io/library/python:3.12-slim
docker buildx imagetools inspect ghcr.io/astral-sh/uv:0.13.7
```

Record the top-level index digest in the corresponding Dockerfile `FROM` line.
When changing the uv version, also update the version used by the CI workflow.
Review the upstream changes and run the container check used in CI.

```bash
bash scripts/test-container.sh
```

Run this check with Docker Compose, uv and host port 8000 available. It builds
without cache, checks the running service and its package inventory, and tests
rejection of a stale lockfile in a disposable build context.

## Development checks

```bash
uv run pytest
uv run ruff check .
uv run mypy src
```

These checks validate the foundation code; they do not measure security effectiveness or ML performance. See [CONTRIBUTING.md](../../CONTRIBUTING.md) for the current contribution status and privacy requirements.

### Security scan

From the repository root, use Python 3.12 and the locked development environment:

```bash
uv sync --locked --dev
uv run --locked python scripts/check-bandit.py
```

CI runs the same command on pushes and pull requests. The gate checks every Python
file under `src/`. Exit 0 means every file was scanned successfully. Exit 1 means
at least one finding reached both thresholds (medium severity and medium confidence).
Exit 2 means the scan failed, its report was inconsistent, or coverage was empty
or incomplete. CI logs only the outcome and counts.

For local investigation, run
`uv run --locked bandit -c pyproject.toml -r src --severity-level medium --confidence-level medium`
to see the rule, file and line. Keep that detailed output local. Fix the cause and rerun
the gate. A reviewed false positive may use a line-specific `# nosec Bxxx` for the
specific rule, with its technical justification alongside the code. Record the reviewer,
supporting evidence and conditions for revisiting the exception privately.
