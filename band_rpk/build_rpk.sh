#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(cd "$DIR/.." && pwd)"
SIGN_DIR="$DIR/sign/debug"
OUT_DIR="$ROOT_DIR/data/rpk"

mkdir -p "$SIGN_DIR" "$DIR/sign/release" "$OUT_DIR"

if [[ ! -f "$SIGN_DIR/private.pem" || ! -f "$SIGN_DIR/certificate.pem" ]]; then
  openssl req -newkey rsa:2048 -nodes -keyout "$SIGN_DIR/private.pem" \
    -x509 -days 3650 -out "$SIGN_DIR/certificate.pem" \
    -subj "/CN=PersonEvoke/O=PersonEvoke/C=CN" >/dev/null 2>&1
  cp "$SIGN_DIR/private.pem" "$DIR/sign/release/private.pem"
  cp "$SIGN_DIR/certificate.pem" "$DIR/sign/release/certificate.pem"
fi

docker build --pull=false -t person-evoke-rpk-builder:latest "$DIR"

docker run --rm -v "$DIR:/workspace" person-evoke-rpk-builder:latest sh -c "aiot build"

RPK_FILE="$(ls -t "$DIR"/dist/*.rpk 2>/dev/null | head -n 1 || true)"
if [[ -z "$RPK_FILE" ]]; then
  echo "ERROR: No .rpk produced in $DIR/dist" >&2
  exit 1
fi

cp "$RPK_FILE" "$OUT_DIR/person-evoke-band.rpk"
echo "Built RPK -> $OUT_DIR/person-evoke-band.rpk ($(wc -c < "$OUT_DIR/person-evoke-band.rpk") bytes)"
