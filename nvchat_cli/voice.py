import json
import os
import queue
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

from .deps import VENV_PY
from .ui import BOLD, DIM, GRAY, NV_EMERALD, NV_GREEN, NV_LIME, RED, RESET, YELLOW, draw_box

REPO_DIR = Path(__file__).resolve().parent.parent
MODELS_DIR = Path.home() / ".local" / "share" / "nvchat" / "models"
VOSK_MODEL_NAME = "vosk-model-small-en-us-0.15"
VOSK_MODEL_URL = f"https://alphacephei.com/vosk/models/{VOSK_MODEL_NAME}.zip"
VOSK_MODEL_DIR = MODELS_DIR / VOSK_MODEL_NAME

SERVICE_NAME = "nvchat-voice.service"
SYSTEMD_USER_DIR = Path.home() / ".config" / "systemd" / "user"
AUTOSTART_DIR = Path.home() / ".config" / "autostart"
LAUNCH_AGENTS_DIR = Path.home() / "Library" / "LaunchAgents"
MAC_PLIST_NAME = "com.nvchat.voice.plist"
LOG_FILE = Path.home() / ".local" / "share" / "nvchat" / "voice.log"

WAKE_PHRASES = (
    "nvchat",
    "nv chat",
    "n v chat",
    "envy chat",
    "in v chat",
    "and v chat",
    "m v chat",
    "any chat",
)
WAKE_REGEX = re.compile(r"\b(nv\s*chat|n\s*v\s*chat|envy\s*chat|in\s*v\s*chat|m\s*v\s*chat)\b", re.IGNORECASE)


def _log(msg: str) -> None:
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def ensure_vosk_model() -> Path:
    if VOSK_MODEL_DIR.is_dir() and any(VOSK_MODEL_DIR.iterdir()):
        return VOSK_MODEL_DIR

    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = MODELS_DIR / f"{VOSK_MODEL_NAME}.zip"
    _log(f"Downloading offline wake-word model ({VOSK_MODEL_NAME}, ~40 MB)...")
    urllib.request.urlretrieve(VOSK_MODEL_URL, zip_path)
    _log("Extracting voice model...")
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(MODELS_DIR)
    zip_path.unlink(missing_ok=True)
    _log(f"Model ready at {VOSK_MODEL_DIR}")
    return VOSK_MODEL_DIR


def _matches_wake_word(text: str) -> bool:
    if not text:
        return False
    norm = " ".join(re.sub(r"[^a-z0-9 ]", " ", text.lower()).split())
    if any(p in norm for p in WAKE_PHRASES):
        return True
    return WAKE_REGEX.search(norm) is not None


def _build_gui_env() -> dict[str, str]:
    env = dict(os.environ)
    uid = os.getuid()
    runtime_dir = Path(env.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}")
    if runtime_dir.exists():
        env["XDG_RUNTIME_DIR"] = str(runtime_dir)
        if not env.get("WAYLAND_DISPLAY"):
            for sock in sorted(runtime_dir.glob("wayland-*")):
                if not sock.name.endswith(".lock"):
                    env["WAYLAND_DISPLAY"] = sock.name
                    break
        bus = runtime_dir / "bus"
        if bus.exists() and not env.get("DBUS_SESSION_BUS_ADDRESS"):
            env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus}"

    if not env.get("DISPLAY"):
        x11_dir = Path("/tmp/.X11-unix")
        if x11_dir.exists():
            xs = sorted(x11_dir.glob("X*"))
            if xs:
                env["DISPLAY"] = ":" + xs[0].name[1:]
        else:
            env["DISPLAY"] = ":0"
    return env


def launch_fullscreen_nvchat() -> bool:
    env = _build_gui_env()
    nvchat_bin = str(REPO_DIR / "nvchat")
    home = str(Path.home())

    if sys.platform == "darwin" and shutil.which("osascript"):
        osa = (
            f'tell application "Terminal"\n'
            f'  activate\n'
            f'  do script "cd {shlex.quote(home)} && {shlex.quote(nvchat_bin)}"\n'
            f'end tell\n'
            f'delay 0.4\n'
            f'tell application "System Events" to tell process "Terminal" to keystroke "f" using {{command down, control down}}'
        )
        subprocess.Popen(["osascript", "-e", osa], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return True

    shell_cmd = f"{shlex.quote(nvchat_bin)}; exec bash"
    candidates = [
        ("gnome-terminal", lambda: ["gnome-terminal", "--full-screen", f"--working-directory={home}", "--", "bash", "-lc", shell_cmd]),
        ("mate-terminal", lambda: ["mate-terminal", "--full-screen", f"--working-directory={home}", "--", "bash", "-lc", shell_cmd]),
        ("xfce4-terminal", lambda: ["xfce4-terminal", "--fullscreen", f"--working-directory={home}", "-e", f"bash -lc {shlex.quote(shell_cmd)}"]),
        ("kitty", lambda: ["kitty", "--start-as=fullscreen", "--directory", home, "bash", "-lc", shell_cmd]),
        ("alacritty", lambda: ["alacritty", "-o", 'window.startup_mode="Fullscreen"', "--working-directory", home, "-e", "bash", "-lc", shell_cmd]),
        ("konsole", lambda: ["konsole", "--fullscreen", "--workdir", home, "-e", "bash", "-lc", shell_cmd]),
        ("tilix", lambda: ["tilix", f"--working-directory={home}", "-e", f"bash -lc {shlex.quote(shell_cmd)}"]),
        ("x-terminal-emulator", lambda: ["x-terminal-emulator", "-e", f"bash -lc {shlex.quote(shell_cmd)}"]),
    ]

    for bin_name, build_cmd in candidates:
        if shutil.which(bin_name):
            proc = subprocess.Popen(
                build_cmd(),
                cwd=home,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            _log(f"Launched fullscreen {bin_name} (pid {proc.pid})")
            if bin_name in ("tilix", "x-terminal-emulator") and shutil.which("wmctrl"):
                time.sleep(0.6)
                subprocess.run(["wmctrl", "-r", ":ACTIVE:", "-b", "add,fullscreen"], env=env, capture_output=True)
            return True

    _log("Error: No supported desktop terminal emulator found.")
    return False


def _pick_input_device(sd):
    try:
        devs = sd.query_devices()
        default_in = sd.default.device[0] if isinstance(sd.default.device, (list, tuple)) else sd.default.device
        if isinstance(default_in, int) and 0 <= default_in < len(devs) and devs[default_in].get("max_input_channels", 0) > 0:
            return default_in, int(devs[default_in].get("default_samplerate") or 16000)
        for idx, d in enumerate(devs):
            if d.get("max_input_channels", 0) > 0:
                return idx, int(d.get("default_samplerate") or 16000)
    except Exception:
        pass
    return None, 0


def run_voice_listener() -> None:
    try:
        import numpy as np
        import sounddevice as sd
        import vosk
    except ImportError as e:
        _log(f"Missing voice dependency ({e}). Run 'nvchat --check' first.")
        sys.exit(1)

    vosk.SetLogLevel(-1)
    model_path = ensure_vosk_model()
    model = vosk.Model(str(model_path))

    _log("nvchat voice listener started — looking for microphone...")

    while True:
        dev_idx, native_rate = _pick_input_device(sd)
        if dev_idx is None:
            time.sleep(5)
            continue

        # Prefer 16kHz directly; fall back to mic's native rate and downsample
        rates_to_try = [16000] if native_rate == 16000 else [16000, native_rate]
        opened = False

        for rate in rates_to_try:
            audio_q: queue.Queue[bytes] = queue.Queue(maxsize=40)
            rec = vosk.KaldiRecognizer(model, 16000)
            last_trigger = 0.0

            def callback(indata, _frames, _time_info, status) -> None:
                if status:
                    pass
                arr = np.frombuffer(indata, dtype=np.int16)
                if rate != 16000 and len(arr) > 0:
                    target_len = max(1, int(len(arr) * 16000 / rate))
                    idx = np.linspace(0, len(arr) - 1, target_len).astype(np.int32)
                    arr = arr[idx]
                try:
                    audio_q.put_nowait(arr.tobytes())
                except queue.Full:
                    pass

            try:
                block = max(1024, rate // 4)
                with sd.RawInputStream(samplerate=rate, blocksize=block, device=dev_idx, dtype="int16", channels=1, callback=callback):
                    opened = True
                    dev_name = sd.query_devices(dev_idx).get("name", f"device #{dev_idx}")
                    _log(f"Listening on mic '{dev_name}' ({rate}Hz) for wake word 'nvchat'...")

                    while True:
                        try:
                            pcm = audio_q.get(timeout=2.0)
                        except queue.Empty:
                            # Verify mic is still plugged in
                            cur_dev, _ = _pick_input_device(sd)
                            if cur_dev is None:
                                raise RuntimeError("Microphone disconnected")
                            continue

                        matched_text = ""
                        if rec.AcceptWaveform(pcm):
                            res = json.loads(rec.Result())
                            txt = res.get("text", "")
                            if _matches_wake_word(txt):
                                matched_text = txt
                        else:
                            part = json.loads(rec.PartialResult())
                            ptxt = part.get("partial", "")
                            if _matches_wake_word(ptxt):
                                matched_text = ptxt

                        if matched_text:
                            now = time.monotonic()
                            if now - last_trigger >= 5.0:
                                last_trigger = now
                                _log(f"Wake word heard ('{matched_text}') -> opening fullscreen nvchat!")
                                launch_fullscreen_nvchat()
                            rec.Reset()
            except KeyboardInterrupt:
                _log("Voice listener stopped.")
                return
            except Exception as e:
                _log(f"Audio stream reset ({e}); re-scanning for mic...")
                break

        if not opened:
            time.sleep(5)
        else:
            time.sleep(2)


def _exec_cmd() -> list[str]:
    py = str(VENV_PY) if VENV_PY.exists() else sys.executable
    return [py, str(REPO_DIR / "nvchat"), "--listen"]


def install_voice_service() -> None:
    ensure_vosk_model()
    cmd = _exec_cmd()
    cmd_str = " ".join(shlex.quote(c) for c in cmd)

    if sys.platform == "darwin":
        LAUNCH_AGENTS_DIR.mkdir(parents=True, exist_ok=True)
        plist_path = LAUNCH_AGENTS_DIR / MAC_PLIST_NAME
        args_xml = "\n".join(f"      <string>{c}</string>" for c in cmd)
        plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.nvchat.voice</string>
  <key>ProgramArguments</key>
  <array>
{args_xml}
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>{LOG_FILE}</string>
  <key>StandardErrorPath</key><string>{LOG_FILE}</string>
</dict>
</plist>
"""
        plist_path.write_text(plist, encoding="utf-8")
        subprocess.run(["launchctl", "unload", str(plist_path)], capture_output=True)
        subprocess.run(["launchctl", "load", str(plist_path)], check=False)
        print(f"{NV_GREEN}✓ Installed & started macOS LaunchAgent:{RESET} {plist_path}")
        return

    # Linux: prefer systemd --user service, fallback to XDG autostart
    has_systemd_user = shutil.which("systemctl") is not None and subprocess.run(["systemctl", "--user", "status"], capture_output=True).returncode in (0, 3)
    if has_systemd_user:
        SYSTEMD_USER_DIR.mkdir(parents=True, exist_ok=True)
        unit_path = SYSTEMD_USER_DIR / SERVICE_NAME
        unit = f"""[Unit]
Description=nvchat Voice Wake-Word Listener
After=graphical-session.target pipewire.service pulseaudio.service sound.target

[Service]
Type=simple
ExecStart={cmd_str}
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=default.target
"""
        unit_path.write_text(unit, encoding="utf-8")
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
        res = subprocess.run(["systemctl", "--user", "enable", "--now", SERVICE_NAME], capture_output=True, text=True)
        if res.returncode == 0:
            print(f"{NV_GREEN}✓ Installed & started systemd boot service:{RESET} {unit_path}")
            print(f"{DIM}Say 'nvchat' into your mic anytime to launch a fullscreen terminal!{RESET}")
            return
        print(f"{YELLOW}systemd --user enable returned: {res.stderr.strip()}{RESET}")

    # XDG autostart fallback for non-systemd distros
    AUTOSTART_DIR.mkdir(parents=True, exist_ok=True)
    desktop_path = AUTOSTART_DIR / "nvchat-voice.desktop"
    desktop = f"""[Desktop Entry]
Type=Application
Name=nvchat Voice Wake-Word
Comment=Listen for 'nvchat' and open fullscreen terminal
Exec={cmd_str}
Hidden=false
NoDisplay=true
X-GNOME-Autostart-enabled=true
"""
    desktop_path.write_text(desktop, encoding="utf-8")
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    print(f"{NV_GREEN}✓ Installed XDG autostart & launched listener:{RESET} {desktop_path}")


def uninstall_voice_service() -> None:
    if sys.platform == "darwin":
        plist_path = LAUNCH_AGENTS_DIR / MAC_PLIST_NAME
        if plist_path.exists():
            subprocess.run(["launchctl", "unload", str(plist_path)], capture_output=True)
            plist_path.unlink()
            print(f"{NV_GREEN}✓ Removed macOS LaunchAgent.{RESET}")
            return
        print(f"{DIM}Voice LaunchAgent was not installed.{RESET}")
        return

    removed = False
    if shutil.which("systemctl"):
        subprocess.run(["systemctl", "--user", "disable", "--now", SERVICE_NAME], capture_output=True)
        unit_path = SYSTEMD_USER_DIR / SERVICE_NAME
        if unit_path.exists():
            unit_path.unlink()
            removed = True
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)

    desktop_path = AUTOSTART_DIR / "nvchat-voice.desktop"
    if desktop_path.exists():
        desktop_path.unlink()
        removed = True

    if removed:
        print(f"{NV_GREEN}✓ Stopped & removed nvchat voice boot service.{RESET}")
    else:
        print(f"{DIM}Voice boot service was not installed.{RESET}")


def print_voice_status() -> None:
    lines = [f"{NV_GREEN}{BOLD}◆ nvchat Voice Wake-Word Service{RESET}"]
    lines.append(f"  {GRAY}Wake Word   {RESET}'nvchat'")
    lines.append(f"  {GRAY}Vosk Model  {RESET}{NV_GREEN + '✓ ready' + RESET if VOSK_MODEL_DIR.is_dir() else YELLOW + 'not downloaded yet' + RESET}")

    if sys.platform == "darwin":
        plist = LAUNCH_AGENTS_DIR / MAC_PLIST_NAME
        lines.append(f"  {GRAY}LaunchAgent {RESET}{NV_GREEN + 'installed' + RESET if plist.exists() else DIM + 'not installed' + RESET}")
    else:
        unit_path = SYSTEMD_USER_DIR / SERVICE_NAME
        desktop_path = AUTOSTART_DIR / "nvchat-voice.desktop"
        if unit_path.exists() and shutil.which("systemctl"):
            st = subprocess.run(["systemctl", "--user", "is-active", SERVICE_NAME], capture_output=True, text=True).stdout.strip()
            en = subprocess.run(["systemctl", "--user", "is-enabled", SERVICE_NAME], capture_output=True, text=True).stdout.strip()
            color = NV_LIME if st == "active" else YELLOW
            lines.append(f"  {GRAY}systemd     {RESET}{color}{st}{RESET} {DIM}(boot: {en}){RESET}")
        elif desktop_path.exists():
            lines.append(f"  {GRAY}Autostart   {RESET}{NV_GREEN}installed{RESET} {DIM}({desktop_path}){RESET}")
        else:
            lines.append(f"  {GRAY}Boot Service{RESET}{DIM}not installed (run /voice install){RESET}")

    lines.append(f"  {GRAY}Log File    {RESET}{DIM}{LOG_FILE}{RESET}")
    draw_box(lines, border_color=NV_EMERALD)
    print()


def print_voice_logs(tail: int = 30) -> None:
    if not LOG_FILE.exists():
        print(f"{DIM}No voice logs yet at {LOG_FILE}{RESET}")
        return
    lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
    for ln in lines[-tail:]:
        print(f"  {DIM}{ln}{RESET}")
    print()
  
