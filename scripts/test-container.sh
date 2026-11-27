#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
work=$(mktemp -d)
export COMPOSE_FILE="$PWD/compose.yaml"
export COMPOSE_PROJECT_NAME="mendes-check-${work##*.}"
COMPOSE_PROJECT_NAME=${COMPOSE_PROJECT_NAME,,}
trap 'docker compose down --rmi local; rm -rf -- "$work"' EXIT

docker compose config -q
docker compose build --no-cache
docker compose up --no-build --wait --wait-timeout 60
uv export --locked --no-default-groups --no-emit-project --format pylock.toml \
    --output-file "$work/pylock.toml" --quiet
uv run --locked python -I scripts/check-container.py "$work/pylock.toml"

# Exercise the actual Dockerfile with a stale manifest in a disposable context.
mkdir "$work/stale"
cp -R Dockerfile .dockerignore README.md pyproject.toml uv.lock src "$work/stale/"
uv add --project "$work/stale" --group stale-lock-probe --frozen --offline packaging
cmp uv.lock "$work/stale/uv.lock"
if docker build --no-cache --progress=plain "$work/stale" > "$work/build.log" 2>&1; then
    echo "Build accepted a stale lockfile" >&2
    exit 1
fi
if ! grep -F 'needs to be updated' "$work/build.log" | grep -F 'uv.lock'; then
    cat "$work/build.log" >&2
    exit 1
fi
echo "Clean build rejected the stale lockfile"
