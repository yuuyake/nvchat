import hashlib
import importlib.util
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from .ui import BOLD, DIM, GRAY, NV_EMERALD, NV_GREEN, NV_LIME, NV_MINT, RED, RESET, YELLOW, draw_box

REPO_DIR = Path(__file__).resolve().parent.parent
REQ_FILE = REPO_DIR / "requirements.txt"
VENV_DIR = Path.home() / ".local" / "share" / "nvchat" / "venv"
VENV_PY = VENV_DIR / "bin" / "python3"
REQ_HASH_FILE = VENV_DIR / ".req_sha256"
MOLI_INSTALLER_URL = "https://github.com/lexmount/moli/releases/latest/download/moli-installer.sh"

PY_MODULE_TO_PIP = {
    "pyautogui": "pyautogui",
    "pynput": "pynput",
    "cv2": "opencv-python-headless",
    "PIL": "pillow",
    "vosk": "vosk",
    "sounddevice": "sounddevice",
}


def find_moli_bin() -> str | None:
    found = shutil.which("moli")
    if found:
        return found
    for cand in (
        Path.home() / ".local" / "bin" / "moli",
        Path.home() / ".moli" / "bin" / "moli",
        Path.home() / ".cargo" / "bin" / "moli",
        Path("/usr/local/bin/moli"),
    ):
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return None


def _detect_pkg_manager() -> str:
    if sys.platform == "darwin":
        return "brew" if shutil.which("brew") else "unknown"
    for pm in ("apt-get", "dnf", "pacman", "zypper"):
        if shutil.which(pm):
            return pm
    return "unknown"


def _pkg_name_for(pm: str, logical: str) -> str:
    table = {
        "apt-get": {"curl": "curl", "tk": "python3-tk", "venv": "python3-venv", "portaudio": "libportaudio2", "xdotool": "xdotool", "scrot": "scrot", "wmctrl": "wmctrl", "tmux": "tmux"},
        "dnf": {"curl": "curl", "tk": "python3-tkinter", "venv": "python3", "portaudio": "portaudio", "xdotool": "xdotool", "scrot": "scrot", "wmctrl": "wmctrl", "tmux": "tmux"},
        "pacman": {"curl": "curl", "tk": "tk", "venv": "python", "portaudio": "portaudio", "xdotool": "xdotool", "scrot": "scrot", "wmctrl": "wmctrl", "tmux": "tmux"},
        "zypper": {"curl": "curl", "tk": "python3-tk", "venv": "python3", "portaudio": "libportaudio2", "xdotool": "xdotool", "scrot": "scrot", "wmctrl": "wmctrl", "tmux": "tmux"},
        "brew": {"curl": "curl", "tk": "python-tk", "portaudio": "portaudio", "tmux": "tmux"},
    }
    return table.get(pm, {}).get(logical, logical)


def _has_portaudio() -> bool:
    if sys.platform == "darwin":
        return shutil.which("brew") is None or any(
            p.exists() for p in (Path("/opt/homebrew/lib/libportaudio.dylib"), Path("/usr/local/lib/libportaudio.dylib"))
        )
    if shutil.which("ldconfig"):
        res = subprocess.run(["ldconfig", "-p"], capture_output=True, text=True)
        if "libportaudio" in res.stdout:
            return True
    return any(
        Path(d).glob("libportaudio*")
        for d in ("/usr/lib", "/usr/lib/x86_64-linux-gnu", "/usr/lib/aarch64-linux-gnu", "/usr/lib64")
        if Path(d).exists()
    )


def _install_system_packages(pm: str, pkgs: list[str]) -> bool:
    if not pkgs:
        return True
    if pm == "apt-get":
        r1 = subprocess.run(["sudo", "apt-get", "update"])
        r2 = subprocess.run(["sudo", "apt-get", "install", "-y", *pkgs])
        return r1.returncode == 0 and r2.returncode == 0
    if pm == "dnf":
        return subprocess.run(["sudo", "dnf", "install", "-y", *pkgs]).returncode == 0
    if pm == "pacman":
        return subprocess.run(["sudo", "pacman", "-Sy", "--noconfirm", *pkgs]).returncode == 0
    if pm == "zypper":
        return subprocess.run(["sudo", "zypper", "install", "-y", *pkgs]).returncode == 0
    if pm == "brew":
        return subprocess.run(["brew", "install", *pkgs]).returncode == 0
    print(f"{YELLOW}Unknown package manager — please install manually: {', '.join(pkgs)}{RESET}")
    return False


def _req_hash() -> str:
    if REQ_FILE.exists():
        return hashlib.sha256(REQ_FILE.read_bytes()).hexdigest()[:16]
    return ""


def _venv_has_module(mod_name: str) -> bool:
    if Path(sys.prefix) == VENV_DIR:
        return importlib.util.find_spec(mod_name) is not None
    if not VENV_PY.exists():
        return False
    res = subprocess.run(
        [str(VENV_PY), "-c", f"import importlib.util, sys; sys.exit(0 if importlib.util.find_spec({mod_name!r}) else 1)"],
        capture_output=True,
    )
    return res.returncode == 0


def check_missing() -> tuple[list[str], list[str], bool]:
    """Returns (missing_system_packages, missing_pip_packages, missing_moli)."""
    pm = _detect_pkg_manager()
    missing_sys: list[str] = []

    bins = ["curl", "tmux"]
    if sys.platform.startswith("linux"):
        bins.extend(["xdotool", "scrot", "wmctrl"])

    for b in bins:
        if not shutil.which(b):
            missing_sys.append(_pkg_name_for(pm, b))

    if not _has_portaudio():
        missing_sys.append(_pkg_name_for(pm, "portaudio"))

    if importlib.util.find_spec("tkinter") is None:
        missing_sys.append(_pkg_name_for(pm, "tk"))
    if sys.platform.startswith("linux") and (importlib.util.find_spec("venv") is None or importlib.util.find_spec("ensurepip") is None):
        missing_sys.append(_pkg_name_for(pm, "venv"))

    missing_pip: list[str] = []
    if not VENV_PY.exists():
        missing_pip = list(PY_MODULE_TO_PIP.values())
    else:
        for mod, pip_name in PY_MODULE_TO_PIP.items():
            if not _venv_has_module(mod):
                missing_pip.append(pip_name)
        if REQ_FILE.exists():
            cur_h = _req_hash()
            old_h = REQ_HASH_FILE.read_text(encoding="utf-8").strip() if REQ_HASH_FILE.exists() else ""
            if cur_h and cur_h != old_h and not missing_pip:
                missing_pip = ["requirements.txt"]

    missing_moli = find_moli_bin() is None
    return sorted(set(missing_sys)), missing_pip, missing_moli


def ensure_dependencies(auto_confirm: bool = False, reexec_into_venv: bool = True) -> bool:
    missing_sys, missing_pip, missing_moli = check_missing()

    if not missing_sys and not missing_pip and not missing_moli:
        if reexec_into_venv and VENV_PY.exists() and Path(sys.prefix) != VENV_DIR and os.environ.get("NVCHAT_IN_VENV") != "1":
            os.environ["NVCHAT_IN_VENV"] = "1"
            os.execv(str(VENV_PY), [str(VENV_PY), str(REPO_DIR / "nvchat"), *sys.argv[1:]])
        return True

    pm = _detect_pkg_manager()
    print(f"\n{YELLOW}{BOLD}⚠ Missing nvchat dependencies detected:{RESET}")
    if missing_sys:
        print(f"  {GRAY}System ({pm}):{RESET} {', '.join(missing_sys)}")
    if missing_pip:
        print(f"  {GRAY}Python (venv):{RESET} {', '.join(missing_pip)}")
    if missing_moli:
        print(f"  {GRAY}Web Browser :{RESET} moli (lexmount/moli Rust headless browser)")

    if not auto_confirm:
        if not sys.stdin.isatty():
            print(f"{RED}Run 'nvchat --check' interactively to install missing packages.{RESET}", file=sys.stderr)
            return False
        ans = input(f"\n{NV_GREEN}Install missing packages now? [Y/n]: {RESET}").strip().lower()
        if ans not in ("", "y", "yes"):
            print(f"{YELLOW}Skipping install — falling back to basic tools where needed.{RESET}\n")
            return False

    if missing_sys:
        print(f"\n{NV_MINT}==> Installing system packages ({pm}): {' '.join(missing_sys)}{RESET}")
        if not _install_system_packages(pm, missing_sys):
            print(f"{YELLOW}System package install had errors; continuing...{RESET}")

    if missing_pip or not VENV_PY.exists():
        print(f"\n{NV_MINT}==> Setting up venv in {VENV_DIR}...{RESET}")
        VENV_DIR.parent.mkdir(parents=True, exist_ok=True)
        if not VENV_PY.exists():
            vr = subprocess.run([sys.executable, "-m", "venv", str(VENV_DIR)])
            if vr.returncode != 0:
                print(f"{RED}Failed to create venv.{RESET}")
                return False

        pip_bin = str(VENV_DIR / "bin" / "pip")
        subprocess.run([pip_bin, "install", "--upgrade", "pip"], check=False)
        if REQ_FILE.exists():
            pr = subprocess.run([pip_bin, "install", "-r", str(REQ_FILE)])
        else:
            pr = subprocess.run([pip_bin, "install", *PY_MODULE_TO_PIP.values()])
        if pr.returncode != 0:
            print(f"{RED}pip install failed.{RESET}")
            return False
        if REQ_FILE.exists():
            REQ_HASH_FILE.write_text(_req_hash() + "\n", encoding="utf-8")

    if missing_moli:
        print(f"\n{NV_MINT}==> Installing Moli headless browser...{RESET}")
        mr = subprocess.run(
            ["bash", "-c", f"curl --proto '=https' --tlsv1.2 -fsSL {MOLI_INSTALLER_URL} | sh"]
        )
        moli_alt = Path.home() / ".moli" / "bin" / "moli"
        local_moli = Path.home() / ".local" / "bin" / "moli"
        if moli_alt.exists() and not local_moli.exists():
            local_moli.parent.mkdir(parents=True, exist_ok=True)
            local_moli.symlink_to(moli_alt)
        if mr.returncode != 0 or find_moli_bin() is None:
            print(f"{YELLOW}Moli install skipped/failed — web_fetch will use urllib fallback.{RESET}")

    print(f"{NV_GREEN}✓ Dependency setup finished!{RESET}\n")

    if reexec_into_venv and VENV_PY.exists() and Path(sys.prefix) != VENV_DIR and os.environ.get("NVCHAT_IN_VENV") != "1":
        os.environ["NVCHAT_IN_VENV"] = "1"
        os.execv(str(VENV_PY), [str(VENV_PY), str(REPO_DIR / "nvchat"), *sys.argv[1:]])

    return True


def print_doctor_report() -> None:
    moli_bin = find_moli_bin()
    moli_ver = ""
    if moli_bin:
        vr = subprocess.run([moli_bin, "--version"], capture_output=True, text=True)
        moli_ver = vr.stdout.strip() or vr.stderr.strip()

    rows = [
        f"{NV_GREEN}{BOLD}◆ nvchat Environment & Backend Check{RESET}",
        f"  {GRAY}Platform    {RESET}{platform.system()} {platform.release()} ({platform.machine()})",
        f"  {GRAY}Python      {RESET}{sys.executable}",
        f"  {GRAY}In Venv     {RESET}{NV_GREEN if Path(sys.prefix) == VENV_DIR else YELLOW}{Path(sys.prefix) == VENV_DIR}{RESET} {DIM}({sys.prefix}){RESET}",
        f"  {GRAY}Display     {RESET}{os.environ.get('DISPLAY', '(unset)')}  {GRAY}Session:{RESET} {os.environ.get('XDG_SESSION_TYPE', 'native')}",
        "",
    ]

    for mod, label in [("pyautogui", "PyAutoGUI"), ("pynput", "pynput"), ("cv2", "OpenCV"), ("PIL", "Pillow"), ("tkinter", "Tkinter"), ("vosk", "Vosk"), ("sounddevice", "SoundDevice")]:
        ok = importlib.util.find_spec(mod) is not None
        status = f"{NV_GREEN}✓ installed{RESET}" if ok else f"{RED}✗ missing{RESET}"
        rows.append(f"  {GRAY}{label:<12}{RESET}{status}")

    moli_status = f"{NV_GREEN}✓ {moli_ver or moli_bin}{RESET}" if moli_bin else f"{RED}✗ missing{RESET}"
    rows.append(f"  {GRAY}{'Moli':<12}{RESET}{moli_status}")

    bins = ("curl", "tmux", "xdotool", "scrot", "wmctrl") if sys.platform.startswith("linux") else ("curl", "tmux", "screencapture")
    for b in bins:
        ok = shutil.which(b) is not None
        status = f"{NV_GREEN}✓ installed{RESET}" if ok else f"{RED}✗ missing{RESET}"
        rows.append(f"  {GRAY}{b:<12}{RESET}{status}")

    if os.environ.get("DISPLAY") or sys.platform == "darwin":
        rows.append("")
        for label, stmt in [
            ("PyAutoGUI GUI", "import pyautogui; pyautogui.size()"),
            ("pynput GUI", "from pynput import mouse, keyboard; mouse.Controller().position"),
            ("OpenCV", "import cv2; cv2.__version__"),
            ("Mic Input", "import sounddevice as sd; devs = [d for d in sd.query_devices() if d.get('max_input_channels', 0) > 0]; assert devs"),
        ]:
            try:
                exec(stmt, {})
                rows.append(f"  {GRAY}{label:<14}{RESET}{NV_LIME}✓ active{RESET}")
            except Exception as e:
                rows.append(f"  {GRAY}{label:<14}{RESET}{RED}✗ {type(e).__name__}: {e}{RESET}")

    draw_box(rows, border_color=NV_EMERALD)
    print()
    
