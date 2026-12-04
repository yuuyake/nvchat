#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${HOME}/.local/bin"

chmod +x "${SCRIPT_DIR}/nvchat"
mkdir -p "${BIN_DIR}"
ln -sf "${SCRIPT_DIR}/nvchat" "${BIN_DIR}/nvchat"

echo "Installed: ${BIN_DIR}/nvchat -> ${SCRIPT_DIR}/nvchat"

case ":${PATH}:" in
  *":${BIN_DIR}:"*)
    echo "Ready! Run 'nvchat --set-key' or 'nvchat' to start."
    ;;
  *)
    echo ""
    echo "Note: ${BIN_DIR} is not currently in your PATH."
    echo "On Linux Mint, log out and back in (or run: export PATH=\"\$HOME/.local/bin:\$PATH\")"
    ;;
esac
