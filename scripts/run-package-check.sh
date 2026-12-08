#!/usr/bin/env bash
set -euo pipefail

source_file=$1
mode=$2
shift 2
[[ ${1-} == -- ]] || { echo "Expected executor delimiter --" >&2; exit 2; }
shift
executor=()
validator_args=()
while (($#)) && [[ $1 != -- ]]; do executor+=("$1"); shift; done
[[ ${1-} == -- ]] || { echo "Expected validator argument delimiter --" >&2; exit 2; }
shift
validator_args=("$@")
validator=$(mktemp)
trap 'rm -f -- "$validator"' EXIT

if ! cat -- "$source_file" > "$validator"; then
    echo "Failed to read validator source: $source_file" >&2
    exit 1
fi
if [[ ! -s "$validator" ]]; then
    echo "Validator source is empty: $source_file" >&2
    exit 1
fi

if ! grep -q '[^[:space:]]' "$validator"; then
    echo "Validator source has no executable content: $source_file" >&2
    exit 1
fi

completion_token=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
validator_args+=(--completion-token "$completion_token")

if ! result=$("${executor[@]}" -c "$(<"$validator")" "$mode" "${validator_args[@]}"); then
    echo "Package validation command failed" >&2
    exit 1
fi
if [[ "$result" != "MENDES_SHIELD_VALIDATION_COMPLETE:$completion_token" ]]; then
    printf '%s\n' "$result" >&2
    echo "Package validation completion proof missing or invalid" >&2
    exit 1
fi
