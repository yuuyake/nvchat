#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${HOME}/.local/bin"
VENV_DIR="${HOME}/.local/share/nvchat/venv"

echo "==> Installing system dependencies (requires sudo)..."
sudo apt update
sudo apt install -y curl python3-venv python3-tk python3-dev xdotool scrot wmctrl tmux

echo "==> Setting up isolated Python environment in ${VENV_DIR}..."
mkdir -p "$(dirname "${VENV_DIR}")"
python3 -m venv "${VENV_DIR}"
"${VENV_DIR}/bin/pip" install --upgrade pip
"${VENV_DIR}/bin/pip" install -r "${SCRIPT_DIR}/requirements.txt"

if ! command -v moli >/dev/null 2>&1 && [ ! -x "${HOME}/.local/bin/moli" ] && [ ! -x "${HOME}/.moli/bin/moli" ]; then
  echo "==> Installing Moli headless browser (lexmount/moli)..."
  curl --proto '=https' --tlsv1.2 -fsSL https://github.com/lexmount/moli/releases/latest/download/moli-installer.sh | sh
fi

if [ -x "${HOME}/.moli/bin/moli" ] && [ ! -e "${BIN_DIR}/moli" ]; then
  mkdir -p "${BIN_DIR}"
  ln -sf "${HOME}/.moli/bin/moli" "${BIN_DIR}/moli"
fi

echo "==> Verifying installed libraries..."
"${VENV_DIR}/bin/python3" -c "import cv2, PIL; print('OpenCV:', cv2.__version__, '| Pillow:', PIL.__version__)"

chmod +x "${SCRIPT_DIR}/nvchat" "${SCRIPT_DIR}/install.sh"
mkdir -p "${BIN_DIR}"
ln -sf "${SCRIPT_DIR}/nvchat" "${BIN_DIR}/nvchat"

echo ""
echo "Installed: ${BIN_DIR}/nvchat -> ${SCRIPT_DIR}/nvchat"

case ":${PATH}:" in
  *":${BIN_DIR}:"*)
    echo "Ready! Run 'nvchat --set-key' or 'nvchat' to start."
    ;;
  *)
    echo "Adding ${BIN_DIR} to ~/.bashrc..."
    grep -qxF 'export PATH="$HOME/.local/bin:$PATH"' "${HOME}/.bashrc" || echo 'export PATH="$HOME/.local/bin:$PATH"' >> "${HOME}/.bashrc"
    echo "Run: source ~/.bashrc && nvchat --set-key"
    ;;
esac
