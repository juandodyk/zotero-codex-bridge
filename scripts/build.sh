#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd "$(dirname "$0")/.." && pwd)"
token_file="${ZOTERO_CODEX_BRIDGE_TOKEN_FILE:-$HOME/.codex/zotero-bridge-token}"
version="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$project_dir/manifest.json")"
output_dir="$project_dir/build"

if [[ ${1:-} == --release && $# -eq 1 ]]; then
  output_dir="$output_dir/release"
elif [[ $# -ne 0 ]]; then
  echo "Usage: build.sh [--release]" >&2
  exit 2
fi

output_file="$output_dir/zotero-codex-bridge-$version.xpi"

staging_dir="$(mktemp -d)"
trap 'rm -rf "$staging_dir"' EXIT
mkdir -p "$output_dir"
cp "$project_dir/manifest.json" "$project_dir/bootstrap.js" "$project_dir/README.md" "$staging_dir/"
mkdir -p "$staging_dir/icons"
cp "$project_dir/icons/icon.png" "$project_dir/icons/icon@2x.png" "$staging_dir/icons/"

if [[ ${1:-} != --release ]]; then
  if [[ ! -f "$token_file" ]]; then
    echo "Missing bridge token: $token_file" >&2
    echo "Create one with: umask 077; openssl rand -hex 32 > '$token_file'" >&2
    exit 1
  fi
  token="$(tr -d '\r\n' < "$token_file")"
  if [[ ! "$token" =~ ^[0-9a-fA-F]{64}$ ]]; then
    echo "Bridge token must be exactly 64 hexadecimal characters" >&2
    exit 1
  fi
  TOKEN="$token" perl -pi -e 's/__CODEX_BRIDGE_TOKEN__/$ENV{TOKEN}/g' "$staging_dir/bootstrap.js"
fi

(
  cd "$staging_dir"
  zip -q -r "$output_file" manifest.json bootstrap.js README.md icons
)

unzip -t "$output_file" >/dev/null
echo "$output_file"
