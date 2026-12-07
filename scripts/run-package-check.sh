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

if ! "${executor[@]}" -c "$(<"$validator")" "$mode" "${validator_args[@]}"; then
    echo "Package validation command failed" >&2
    exit 1
fi
