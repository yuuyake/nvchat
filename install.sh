#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${HOME}/.local/bin"
VENV_DIR="${HOME}/.local/share/nvchat/venv"
OS_NAME="$(uname -s)"

echo "==> Installing system dependencies for ${OS_NAME}..."
if [ "${OS_NAME}" = "Darwin" ]; then
  if command -v brew >/dev/null 2>&1; then
    brew install curl python-tk tmux || true
  else
    echo "Warning: Homebrew not found. Ensure Python 3, Tk, curl, and tmux are installed."
  fi
elif command -v apt-get >/dev/null 2>&1; then
  sudo apt-get update
  sudo apt-get install -y curl python3-venv python3-tk python3-dev xdotool scrot wmctrl tmux
elif command -v dnf >/dev/null 2>&1; then
  sudo dnf install -y curl python3-tkinter python3-devel xdotool scrot wmctrl tmux
elif command -v pacman >/dev/null 2>&1; then
  sudo pacman -Sy --noconfirm curl tk xdotool scrot wmctrl tmux
elif command -v zypper >/dev/null 2>&1; then
  sudo zypper install -y curl python3-tk xdotool scrot wmctrl tmux
else
  echo "Warning: Unknown package manager. Please ensure curl, python3-venv, python3-tk, xdotool, scrot, wmctrl, and tmux are installed."
fi

echo "==> Setting up isolated Python environment in ${VENV_DIR}..."
mkdir -p "$(dirname "${VENV_DIR}")"
python3 -m venv "${VENV_DIR}"
"${VENV_DIR}/bin/pip" install --upgrade pip
"${VENV_DIR}/bin/pip" install -r "${SCRIPT_DIR}/requirements.txt"

if ! command -v moli >/dev/null 2>&1 && [ ! -x "${HOME}/.local/bin/moli" ] && [ ! -x "${HOME}/.moli/bin/moli" ]; then
  echo "==> Installing Moli headless browser (lexmount/moli)..."
  curl --proto '=https' --tlsv1.2 -fsSL https://github.com/lexmount/moli/releases/latest/download/moli-installer.sh | sh || true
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
    SHELL_RC="${HOME}/.bashrc"
    if [ -n "${ZSH_VERSION:-}" ] || [ "${SHELL##*/}" = "zsh" ]; then
      SHELL_RC="${HOME}/.zshrc"
    fi
    grep -qxF 'export PATH="$HOME/.local/bin:$PATH"' "${SHELL_RC}" || echo 'export PATH="$HOME/.local/bin:$PATH"' >> "${SHELL_RC}"
    echo "Added ${BIN_DIR} to ${SHELL_RC}. Run: source ${SHELL_RC} && nvchat --set-key"
    ;;
esac
