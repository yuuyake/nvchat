import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .config import GLOBAL_SKILLS_DIR
from .ui import BOLD, DIM, GRAY, NV_EMERALD, NV_GREEN, NV_LIME, NV_MINT, RED, RESET, YELLOW, draw_box

VALID_TIERS = ("auto", "fast", "smart", "ui", "vision", "heavy")
VALID_EFFORTS = ("low", "medium", "high")


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", name.strip().lower()).strip("-")
    return slug or "custom-skill"


def local_skills_dir(cwd: Path) -> Path:
    return cwd / ".nvchat" / "skills"


def _parse_frontmatter_md(raw: str, fallback_name: str) -> dict:
    text = raw.lstrip("\ufeff")
    meta = {
        "name": fallback_name,
        "description": "",
        "tier": "auto",
        "effort": "medium",
        "instructions": text.strip(),
    }
    if text.startswith("---"):
        lines = text.splitlines()
        end_idx = -1
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                end_idx = i
                break
        if end_idx > 0:
            for ln in lines[1:end_idx]:
                if ":" not in ln:
                    continue
                k, v = ln.split(":", 1)
                k = k.strip().lower()
                v = v.strip().strip('"').strip("'")
                if k == "name" and v:
                    meta["name"] = _slugify(v)
                elif k == "description":
                    meta["description"] = v
                elif k == "tier" and v.lower() in VALID_TIERS:
                    meta["tier"] = v.lower()
                elif k == "effort" and v.lower() in VALID_EFFORTS:
                    meta["effort"] = v.lower()
            meta["instructions"] = "\n".join(lines[end_idx + 1 :]).strip()
    if not meta["description"] and meta["instructions"]:
        first = meta["instructions"].splitlines()[0].lstrip("# ").strip()
        meta["description"] = first[:80]
    return meta


def _render_skill_md(skill: dict) -> str:
    desc = str(skill.get("description") or "").replace('"', "'")
    return (
        f"---\n"
        f"name: {skill['name']}\n"
        f'description: "{desc}"\n'
        f"tier: {skill.get('tier', 'auto')}\n"
        f"effort: {skill.get('effort', 'medium')}\n"
        f"---\n\n"
        f"{skill.get('instructions', '').strip()}\n"
    )


def _load_skill_file(fp: Path, scope: str) -> dict | None:
    try:
        raw = fp.read_text(encoding="utf-8")
    except OSError:
        return None

    fallback = _slugify(fp.parent.name if fp.name.upper() == "SKILL.MD" else fp.stem)
    if fp.suffix.lower() == ".json":
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                return None
            skill = {
                "name": _slugify(str(data.get("name") or fallback)),
                "description": str(data.get("description") or ""),
                "tier": str(data.get("tier") or "auto").lower(),
                "effort": str(data.get("effort") or "medium").lower(),
                "instructions": str(data.get("instructions") or data.get("prompt") or "").strip(),
            }
        except json.JSONDecodeError:
            return None
    else:
        skill = _parse_frontmatter_md(raw, fallback)

    if skill["tier"] not in VALID_TIERS:
        skill["tier"] = "auto"
    if skill["effort"] not in VALID_EFFORTS:
        skill["effort"] = "medium"
    skill["scope"] = scope
    skill["path"] = str(fp)
    return skill


class SkillManager:
    """Manages global (~/.config/nvchat/skills) and local (<cwd>/.nvchat/skills) reusable skills."""

    def __init__(self, cwd: Path) -> None:
        self.cwd = cwd

    def _scan_dir(self, directory: Path, scope: str) -> dict[str, dict]:
        found: dict[str, dict] = {}
        if not directory.is_dir():
            return found
        for item in sorted(directory.iterdir()):
            if item.is_file() and item.suffix.lower() in (".md", ".json"):
                sk = _load_skill_file(item, scope)
                if sk and sk["instructions"]:
                    found[sk["name"]] = sk
            elif item.is_dir():
                for sub_name in ("SKILL.md", "skill.md", f"{item.name}.md", f"{item.name}.json"):
                    cand = item / sub_name
                    if cand.is_file():
                        sk = _load_skill_file(cand, scope)
                        if sk and sk["instructions"]:
                            found[sk["name"]] = sk
                        break
        return found

    def list_skills(self) -> list[dict]:
        merged = self._scan_dir(GLOBAL_SKILLS_DIR, "global")
        merged.update(self._scan_dir(local_skills_dir(self.cwd), "local"))
        return sorted(merged.values(), key=lambda s: s["name"])

    def get(self, name: str) -> dict | None:
        target = _slugify(name)
        for sk in self.list_skills():
            if sk["name"] == target or sk["name"] == name.strip().lower():
                return sk
        return None

    def create_skill(
        self,
        name: str,
        instructions: str,
        description: str = "",
        tier: str = "auto",
        effort: str = "medium",
        local: bool = False,
    ) -> Path:
        slug = _slugify(name)
        target_dir = local_skills_dir(self.cwd) if local else GLOBAL_SKILLS_DIR
        target_dir.mkdir(parents=True, exist_ok=True)
        out_path = target_dir / f"{slug}.md"
        skill = {
            "name": slug,
            "description": description or instructions.splitlines()[0][:80],
            "tier": tier if tier in VALID_TIERS else "auto",
            "effort": effort if effort in VALID_EFFORTS else "medium",
            "instructions": instructions.strip(),
        }
        out_path.write_text(_render_skill_md(skill), encoding="utf-8")
        return out_path

    def make_interactive(self, name_arg: str = "", local: bool = False) -> Path | None:
        print(f"\n{NV_GREEN}{BOLD}◆ Create New nvchat Skill{RESET} {DIM}({'local' if local else 'global'}){RESET}")
        name = name_arg.strip() or input(f"  {GRAY}Skill name (e.g. rust-audit): {RESET}").strip()
        if not name:
            print(f"{RED}Cancelled: skill name required.{RESET}")
            return None
        desc = input(f"  {GRAY}Short description: {RESET}").strip()
        tier = input(f"  {GRAY}Preferred tier [auto/fast/smart/ui/vision/heavy] (default auto): {RESET}").strip().lower() or "auto"
        effort = input(f"  {GRAY}Effort [low/medium/high] (default medium): {RESET}").strip().lower() or "medium"
        print(f"  {GRAY}Enter skill instructions (finish with a single '.' on its own line):{RESET}")
        lines: list[str] = []
        while True:
            try:
                ln = input(f"  {DIM}> {RESET}")
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if ln.strip() == ".":
                break
            lines.append(ln)
        instructions = "\n".join(lines).strip()
        if not instructions:
            print(f"{RED}Cancelled: instructions cannot be empty.{RESET}")
            return None
        out = self.create_skill(name, instructions, description=desc, tier=tier, effort=effort, local=local)
        print(f"{NV_GREEN}✓ Saved skill '{_slugify(name)}' -> {out}{RESET}\n")
        return out

    def import_skill(self, source: str, local: bool = False, custom_name: str = "") -> dict:
        src = source.strip()
        raw = ""
        fallback = _slugify(custom_name) if custom_name else ""
        is_json = False

        if src.startswith(("http://", "https://")):
            req = urllib.request.Request(src, headers={"User-Agent": "nvchat-skills/1.0"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read(500_000).decode("utf-8", errors="replace")
            url_name = Path(urllib.parse.urlparse(src).path).name
            is_json = url_name.lower().endswith(".json")
            if not fallback:
                fallback = _slugify(Path(url_name).stem or "imported-skill")
        else:
            p = Path(src).expanduser()
            if not p.is_absolute():
                p = (self.cwd / p).resolve()
            if p.is_dir():
                for cand_name in ("SKILL.md", "skill.md"):
                    if (p / cand_name).is_file():
                        p = p / cand_name
                        if not fallback:
                            fallback = _slugify(p.parent.name)
                        break
            if not p.is_file():
                raise FileNotFoundError(f"Skill file not found: {p}")
            raw = p.read_text(encoding="utf-8", errors="replace")
            is_json = p.suffix.lower() == ".json"
            if not fallback:
                fallback = _slugify(p.parent.name if p.name.upper() == "SKILL.MD" else p.stem)

        if is_json:
            data = json.loads(raw)
            skill = {
                "name": _slugify(custom_name or str(data.get("name") or fallback)),
                "description": str(data.get("description") or ""),
                "tier": str(data.get("tier") or "auto").lower(),
                "effort": str(data.get("effort") or "medium").lower(),
                "instructions": str(data.get("instructions") or data.get("prompt") or "").strip(),
            }
        else:
            skill = _parse_frontmatter_md(raw, fallback)
            if custom_name:
                skill["name"] = _slugify(custom_name)

        if not skill["instructions"]:
            raise ValueError("Imported skill has empty instructions.")

        out = self.create_skill(
            skill["name"],
            skill["instructions"],
            description=skill["description"],
            tier=skill["tier"],
            effort=skill["effort"],
            local=local,
        )
        skill["path"] = str(out)
        skill["scope"] = "local" if local else "global"
        return skill

    def export_skill(self, name: str, out_path: str = "") -> Path:
        sk = self.get(name)
        if not sk:
            raise FileNotFoundError(f"Skill '{name}' not found.")
        dest = Path(out_path).expanduser() if out_path else (self.cwd / f"{sk['name']}.skill.md")
        if not dest.is_absolute():
            dest = (self.cwd / dest).resolve()
        if dest.is_dir():
            dest = dest / f"{sk['name']}.skill.md"
        dest.parent.mkdir(parents=True, exist_ok=True)

        if dest.suffix.lower() == ".json":
            payload = {
                "name": sk["name"],
                "description": sk["description"],
                "tier": sk["tier"],
                "effort": sk["effort"],
                "instructions": sk["instructions"],
            }
            dest.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        else:
            dest.write_text(_render_skill_md(sk), encoding="utf-8")
        return dest

    def remove_skill(self, name: str, local: bool | None = None) -> bool:
        target = _slugify(name)
        dirs = []
        if local is True:
            dirs = [local_skills_dir(self.cwd)]
        elif local is False:
            dirs = [GLOBAL_SKILLS_DIR]
        else:
            dirs = [local_skills_dir(self.cwd), GLOBAL_SKILLS_DIR]

        removed = False
        for d in dirs:
            if not d.is_dir():
                continue
            for ext in (".md", ".json"):
                fp = d / f"{target}{ext}"
                if fp.is_file():
                    fp.unlink()
                    removed = True
        return removed

    def print_skills(self) -> None:
        skills = self.list_skills()
        lines = [
            f"{NV_GREEN}{BOLD}◆ nvchat Skills (Local & Global){RESET}",
            f"  {GRAY}Global dir  {RESET}{DIM}{GLOBAL_SKILLS_DIR}{RESET}",
            f"  {GRAY}Local dir   {RESET}{DIM}{local_skills_dir(self.cwd)}{RESET}",
            "",
        ]
        if not skills:
            lines.append(f"  {DIM}No skills saved yet.{RESET}")
            lines.append(f"  {GRAY}Create: {NV_MINT}/skills make <name> [--local]{RESET}")
            lines.append(f"  {GRAY}Import: {NV_MINT}/skills import <file_or_url>{RESET}")
        else:
            for sk in skills:
                badge = f"{NV_LIME}[{sk['scope']}]{RESET}"
                meta = f"{GRAY}tier:{sk['tier']} · {sk['effort']}{RESET}"
                lines.append(f"  {BOLD}{sk['name']:<18}{RESET} {badge} {meta}  {DIM}{sk['description'][:44]}{RESET}")
            lines.append("")
            lines.append(f"  {DIM}Run with /skill <name> [prompt] or @skill:<name> | Export with /skills export <name>{RESET}")
        draw_box(lines, border_color=NV_EMERALD)
        print()

    def show_skill(self, name: str) -> None:
        sk = self.get(name)
        if not sk:
            print(f"{RED}Skill '{name}' not found.{RESET}")
            return
        lines = [
            f"{NV_GREEN}{BOLD}Skill: {sk['name']}{RESET} {NV_LIME}[{sk['scope']}]{RESET}",
            f"  {GRAY}Description {RESET}{sk['description'] or '(none)'}",
            f"  {GRAY}Routing     {RESET}tier:{sk['tier']} · effort:{sk['effort']}",
            f"  {GRAY}File        {RESET}{DIM}{sk['path']}{RESET}",
            "",
        ]
        for ln in sk["instructions"].splitlines()[:18]:
            lines.append(f"  {ln}")
        draw_box(lines, border_color=NV_EMERALD)
        print()
