import difflib
import os
import re
import select
import shutil
import subprocess
import sys
import termios
import threading
import time
import tty
from datetime import date, timedelta
from pathlib import Path

from . import __version__
from .usage import fmt_tokens

IS_TTY = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None

RESET = "\033[0m" if IS_TTY else ""
BOLD = "\033[1m" if IS_TTY else ""
DIM = "\033[2m" if IS_TTY else ""

# NVIDIA Green signature palette
NV_GREEN = "\033[38;5;118m" if IS_TTY else ""
NV_LIME = "\033[38;5;154m" if IS_TTY else ""
NV_EMERALD = "\033[38;5;40m" if IS_TTY else ""
NV_MINT = "\033[38;5;114m" if IS_TTY else ""
NV_FOREST = "\033[38;5;28m" if IS_TTY else ""
NV_DEEP = "\033[38;5;22m" if IS_TTY else ""

CYAN = "\033[38;5;81m" if IS_TTY else ""
YELLOW = "\033[38;5;221m" if IS_TTY else ""
RED = "\033[38;5;203m" if IS_TTY else ""
GRAY = "\033[38;5;244m" if IS_TTY else ""
DARK_GRAY = "\033[38;5;238m" if IS_TTY else ""
