import os
import py_compile
import shutil
import subprocess
from pathlib import Path

from .deps import ensure_dependencies
from .ui import BOLD, DIM, GRAY, NV_GREEN, NV_LIME, RED, RESET, YELLOW, Spinner

REPO_DIR = Path(__file__).resolve().parent.parent


def _git(args: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(REPO_DIR),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def run_update(force: bool = False) -> tuple[bool, str]:
    """
    Pulls latest updates from git origin into REPO_DIR,
    then checks and installs any missing system/Python packages.
    Returns (was_updated, message).
    """
    if not shutil.which("git"):
        msg = "git is not installed. Please install git first."
        print(f"{RED}{msg}{RESET}")
        return False, msg

    if not (REPO_DIR / ".git").exists():
        msg = f"{REPO_DIR} is not a git clone. Re-clone https://github.com/yuuyake/nvchat.git"
        print(f"{RED}{msg}{RESET}")
        return False, msg

    status = _git(["status", "--porcelain"])
    if status.returncode != 0:
        err = status.stderr.strip() or "Failed to inspect git status."
        print(f"{RED}{err}{RESET}")
        return False, err

    if status.stdout.strip():
        if not force:
            print(f"{YELLOW}Local uncommitted changes detected in {REPO_DIR}:{RESET}")
            for line in status.stdout.strip().splitlines()[:10]:
                print(f"  {DIM}{line}{RESET}")
            print(f"\nRun {NV_LIME}/update --force{RESET} (or {NV_LIME}nvchat --update --force{RESET}) to reset and update.")
            return False, "dirty working tree"
        stash = _git(["stash", "push", "-u", "-m", "nvchat-pre-update"])
        if stash.returncode == 0:
            print(f"{DIM}Stashed local changes before updating.{RESET}")

    spinner = Spinner("Checking GitHub for updates", hint="")
    spinner.start()
    fetch = _git(["fetch", "origin"], timeout=45)
    spinner.stop()
    if fetch.returncode != 0:
        err = fetch.stderr.strip() or "git fetch failed."
        print(f"{RED}Update check failed:{RESET} {err}")
        return False, err

    branch_res = _git(["rev-parse", "--abbrev-ref", "HEAD"])
    branch = branch_res.stdout.strip() if branch_res.returncode == 0 else "main"

    upstream_res = _git(["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"])
    upstream = upstream_res.stdout.strip() if upstream_res.returncode == 0 else f"origin/{branch}"

    local_sha = _git(["rev-parse", "HEAD"]).stdout.strip()
    remote_sha = _git(["rev-parse", upstream]).stdout.strip()

    if local_sha and remote_sha and local_sha == remote_sha:
        print(f"{NV_GREEN}✓ Already up to date{RESET} {GRAY}({branch} @ {local_sha[:7]}){RESET}")
        ensure_dependencies(auto_confirm=True, reexec_into_venv=False)
        return False, "already up to date"

    log = _git(["log", "--oneline", f"{local_sha}..{upstream}"])
    if log.stdout.strip():
        print(f"{NV_GREEN}{BOLD}Incoming updates:{RESET}")
        for line in log.stdout.strip().splitlines()[:12]:
            print(f"  {NV_LIME}•{RESET} {line}")

    pull = _git(["pull", "--ff-only", "origin", branch], timeout=45)
    if pull.returncode != 0:
        err = pull.stderr.strip() or pull.stdout.strip() or "git pull failed."
        if force:
            print(f"{YELLOW}Branches diverged; hard-resetting to {upstream} (--force)...{RESET}")
            reset = _git(["reset", "--hard", upstream], timeout=30)
            if reset.returncode != 0:
                r_err = reset.stderr.strip() or "git reset failed."
                print(f"{RED}Reset failed:{RESET} {r_err}")
                return False, r_err
        else:
            print(f"{RED}Pull failed:{RESET} {err}")
            print(f"{YELLOW}Tip:{RESET} Run {NV_LIME}/update --force{RESET} (or {NV_LIME}nvchat --update --force{RESET}) to sync with {upstream}.")
            return False, err

    for exe in (REPO_DIR / "nvchat", REPO_DIR / "install.sh"):
        if exe.exists():
            os.chmod(exe, 0o755)

    try:
        py_files = [REPO_DIR / "nvchat", *(REPO_DIR / "nvchat_cli").glob("*.py")]
        for fp in py_files:
            py_compile.compile(str(fp), doraise=True)
    except py_compile.PyCompileError as e:
        print(f"{RED}Syntax error after update:{RESET} {e}")
        return False, str(e)

    ensure_dependencies(auto_confirm=True, reexec_into_venv=False)

    new_sha = _git(["rev-parse", "--short", "HEAD"]).stdout.strip()
    print(f"{NV_GREEN}✓ Updated nvchat to {new_sha}{RESET}")
    return True, new_sha
