FROM ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 AS uv
FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b AS python

FROM python AS build
WORKDIR /app
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --locked --only-group build --no-build
RUN UV_PROJECT_ENVIRONMENT=/opt/venv uv sync --locked --no-default-groups --no-install-project --no-build
COPY src/ ./src/
RUN uv build --wheel --offline --no-build-isolation --python .venv/bin/python \
    && uv pip install --python /opt/venv/bin/python --offline --no-deps dist/*.whl

FROM scratch AS wheel-artifact
COPY --from=build /app/dist/*.whl /

FROM python AS runtime
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/opt/venv/bin:${PATH}"
RUN groupadd --system app && useradd --system --gid app --home-dir /app app
COPY --from=build /opt/venv /opt/venv
USER app
EXPOSE 8000
CMD ["uvicorn", "mendes_shield.main:app", "--host", "0.0.0.0", "--port", "8000"]
