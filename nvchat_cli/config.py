import getpass
import json
import os
import sys
from pathlib import Path

BASE_URL = "https://integrate.api.nvidia.com/v1"

DEFAULT_TIERS = {
    "router": "nvidia/nemotron-3.5-bolt-e4b",
    "fast": "nvidia/nemotron-3.5-lightning-30b-a3b",
    "smart": "nvidia/nemotron-3.5-super-vl-120b-a12b",
    "vision": "nvidia/nemotron-3.5-super-vl-120b-a12b",
    "heavy": "mistralai/mistral-large-4-1t-a52b",
    "ui": "mistralai/mistral-large-4-1t-a52b",
}

TIER_FALLBACKS = {
    "router": [
        "nvidia/nemotron-3.5-bolt-e4b",
        "nvidia/nemotron-3.5-lightning-30b-a3b",
    ],
    "fast": [
        "nvidia/nemotron-3.5-lightning-30b-a3b",
        "qwen/qwen4-35b-a3b",
        "meta/llama-3.3-70b-instruct",
    ],
    "smart": [
        "nvidia/nemotron-3.5-super-vl-120b-a12b",
        "mistralai/mistral-large-4-1t-a52b",
        "qwen/qwen4-35b-a3b",
        "nvidia/nemotron-3.5-lightning-30b-a3b",
    ],
    "vision": [
        "nvidia/nemotron-3.5-super-vl-120b-a12b",
        "mistralai/mistral-large-4-1t-a52b",
        "qwen/qwen4-35b-a3b",
        "google/gemma-3-12b-it",
        "google/gemma-3-4b-it",
    ],
    "heavy": [
        "mistralai/mistral-large-4-1t-a52b",
        "nvidia/nemotron-3.5-super-vl-120b-a12b",
        "qwen/qwen4-35b-a3b",
        "nvidia/nemotron-3-ultra-550b-a55b",
        "deepseek-ai/deepseek-v4-pro",
        "moonshotai/kimi-k3.1-pro",
    ],
    "ui": [
        "mistralai/mistral-large-4-1t-a52b",
        "nvidia/nemotron-3.5-super-vl-120b-a12b",
        "qwen/qwen4-35b-a3b",
        "moonshotai/kimi-k3.1-pro",
    ],
}

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "nvchat"
CONFIG_FILE = CONFIG_DIR / "config.json"
HISTORY_FILE = CONFIG_DIR / "history"
SESSIONS_DIR = CONFIG_DIR / "sessions"
USAGE_FILE = CONFIG_DIR / "usage.json"
GLOBAL_MCP_FILE = CONFIG_DIR / "mcp.json"
GLOBAL_SKILLS_DIR = CONFIG_DIR / "skills"
SCREENS_DIR = Path("/tmp/nvchat_screens")


def load_config() -> dict:
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def save_config(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    os.chmod(CONFIG_FILE, 0o600)


def get_tiers(cfg: dict) -> dict[str, str]:
    tiers = dict(DEFAULT_TIERS)
    user_tiers = cfg.get("tiers", {})
    if isinstance(user_tiers, dict):
        for k, v in user_tiers.items():
            if k in tiers and isinstance(v, str) and v.strip():
                tiers[k] = v.strip()
    return tiers


def get_api_key(cfg: dict, force_prompt: bool = False, required: bool = True) -> str:
    if not force_prompt:
        env_key = os.environ.get("NVIDIA_API_KEY", "").strip()
        if env_key:
            return env_key
        cfg_key = cfg.get("api_key", "").strip()
        if cfg_key:
            return cfg_key

    if not required:
        return ""

    if not sys.stdin.isatty():
        print(
            "Error: NVIDIA_API_KEY is not set and no saved key was found.\n"
            "Run 'nvchat --set-key' interactively first.",
            file=sys.stderr,
        )
        sys.exit(1)

    print("Get a free API key at: https://build.nvidia.com/settings/api-keys")
    key = getpass.getpass("Enter your NVIDIA API key (nvapi-...): ").strip()
    if not key:
        print("No key entered. Aborting.", file=sys.stderr)
        sys.exit(1)

    save_ans = input("Save key securely to ~/.config/nvchat/config.json? [Y/n]: ").strip().lower()
    if save_ans in ("", "y", "yes"):
        cfg["api_key"] = key
        save_config(cfg)
        print(f"Saved key to {CONFIG_FILE} (chmod 600).")
    return key
