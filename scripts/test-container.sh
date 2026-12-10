#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
work=$(mktemp -d)
context="$work/context"
export COMPOSE_FILE="$context/compose.yaml"
export COMPOSE_PROJECT_NAME="mendes-check-${work##*.}"
COMPOSE_PROJECT_NAME=${COMPOSE_PROJECT_NAME,,}
trap 'docker compose down --rmi local; rm -rf -- "$work"' EXIT

# Build and test one disposable context containing diverse synthetic files.
mkdir -p "$context/src/mendes_shield/nested" "$work/wheels" "$work/admitted"
tar --exclude='./.git' --exclude='./.venv' -cf - . | tar -xf - -C "$context"
for name in .private-a7f1 .settings-b7f2 config-c8f3.yaml notes-d9f4.txt payload-e0f5.bin nested/.hidden-f6a7 nested/local-g8b8.py empty-marker-z1.tmp; do
    printf 'MS003-SYNTHETIC-9c2e71f4\n' > "$context/src/mendes_shield/$name"
done
printf 'MS003-SYNTHETIC-9c2e71f4\n' > "$context/src/extra-h9c9.txt"
: > "$context/src/mendes_shield/empty-marker-z1.tmp"
docker compose config -q
cat > "$work/context-probe.Dockerfile" <<'EOF'
FROM scratch
COPY . /
EOF
docker buildx build --no-cache -f "$work/context-probe.Dockerfile" --output "type=local,dest=$work/admitted" "$context"
python3 - "$work/admitted" <<'PYCONTEXT'
import sys
from pathlib import Path
admitted=Path(sys.argv[1])
actual={str(path.relative_to(admitted)) for path in admitted.rglob("*") if path.is_file()}
expected={"Dockerfile","README.md","LICENSE","pyproject.toml","uv.lock","src/mendes_shield/__init__.py","src/mendes_shield/main.py","src/mendes_shield/contracts.py"}
assert actual == expected, sorted(actual ^ expected)
PYCONTEXT
# The normal build output remains the production runtime. Export its wheel separately.
docker build --no-cache --target build --output "type=local,dest=$work/wheels" "$context"
shopt -s nullglob globstar dotglob
wheels=("$work/wheels"/**/mendes_shield-*.whl)
[[ ${#wheels[@]} -eq 1 ]]
python3 -I scripts/check-package.py wheel "${wheels[0]}" < pyproject.toml
docker compose build --no-cache
docker compose up --build --wait --wait-timeout 60
uv export --locked --no-default-groups --no-emit-project --format pylock.toml \
    --output-file "$work/pylock.toml" --quiet
uv run --locked python -I scripts/check-container.py "$work/pylock.toml"
docker save "${COMPOSE_PROJECT_NAME}-api:latest" > "$work/final-image.tar"
python3 - "$work/final-image.tar" <<'PYLAYERS'
import io, json, sys, tarfile
image=tarfile.open(sys.argv[1])
manifest=json.load(image.extractfile('manifest.json'))
marker=b'MS003-SYNTHETIC-9c2e71f4'
marker_names={'.private-a7f1','.settings-b7f2','config-c8f3.yaml','notes-d9f4.txt','payload-e0f5.bin','.hidden-f6a7','local-g8b8.py','empty-marker-z1.tmp','extra-h9c9.txt','TASKS.md','PROJECT_STATE.md','docus','.env','check-package.py'}
for layer_name in manifest[0]['Layers']:
    layer=tarfile.open(fileobj=io.BytesIO(image.extractfile(layer_name).read()))
    for member in layer:
        assert not marker_names.intersection(set(member.name.split('/'))), member.name
        if member.isfile():
            assert marker not in layer.extractfile(member).read(), member.name
PYLAYERS
# Stream trusted code and manifest into the running, read-only service.
bash scripts/run-package-check.sh scripts/check-package.py installed -- docker compose exec -T api python -I -- < pyproject.toml

# Exercise the actual Dockerfile with a stale manifest in a disposable context.
mkdir "$work/stale"
cp -R Dockerfile .dockerignore README.md LICENSE pyproject.toml uv.lock src "$work/stale/"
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
