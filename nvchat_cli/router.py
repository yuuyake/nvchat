import re
import time
from dataclasses import dataclass

from .client import chat_completion, fetch_models
from .config import TIER_FALLBACKS
from .usage import record_usage

NO_VISION_PHRASES = re.compile(
    r"\b(stop viewing|no images|don't look|dont look|without images|without screenshots|text only)\b",
    re.IGNORECASE,
)

VISION_KEYWORDS = re.compile(
    r"\b(screen|screenshot|desktop|look at my|see my|what is on my|on my monitor|"
    r"cursor|mouse|click|double click|right click|drag|type into)\b|@screen\b",
    re.IGNORECASE,
)

UI_KEYWORDS = re.compile(
    r"\b(ui|ux|css|scss|tailwind|layout|stylesheet|style\.css|responsive|dark mode|"
    r"navbar|sidebar|button|card|theme|frontend|dashboard|design)\b",
    re.IGNORECASE,
)

SMART_KEYWORDS = re.compile(
    r"\b(code|bug|debug|fix|refactor|implement|build|create|write|edit|patch|"
    r"terminal|shell|bash|script|systemctl|docker|git|python|typescript|rust|c\+\+|"
    r"html|localhost|server|browser|website|search|scrape|fetch|file|directory|"
    r"grep|error|traceback|exception|install|configure|linux|api|database|sql|test)\b|@git\b|@url:",
    re.IGNORECASE,
)

HEAVY_KEYWORDS = re.compile(
    r"\b(architect|architecture|entire codebase|full stack|migrate|rewrite|"
    r"multi-file|deep analysis|optimize algorithm|security audit|complex)\b",
    re.IGNORECASE,
)

FAST_GREETING = re.compile(
    r"^(hi|hello|hey|yo|sup|thanks|thank you|ok|cool|what is [^?]{1,40}|"
    r"who are you|help|ping|test)\W*$",
    re.IGNORECASE,
)


@dataclass
class RouteDecision:
    tier: str
    model: str
    reason: str
    latency_ms: float


class SmartRouter:
    def __init__(self, api_key: str, base_url: str, tiers: dict[str, str]) -> None:
        self.api_key = api_key
        self.base_url = base_url
        self.tiers = dict(tiers)
        self._live_models: list[str] | None = None

    def get_live_models(self, refresh: bool = False) -> list[str]:
        if self._live_models is None or refresh:
            try:
                self._live_models = fetch_models(self.api_key, self.base_url)
            except Exception:
                self._live_models = []
        return self._live_models

    def resolve_model_name(self, query: str) -> str:
        """Resolves short names like 'Kimi-K3.1-Pro' -> 'moonshotai/kimi-k3.1-pro' from live catalog."""
        q = query.strip()
        if not q:
            return q
        live = self.get_live_models()
        if not live:
            return q
        q_low = q.lower()
        for m in live:
            if m.lower() == q_low:
                return m
        for m in live:
            if m.split("/")[-1].lower() == q_low:
                return m
        matches = [m for m in live if q_low in m.lower()]
        if matches:
            return min(matches, key=len)
        return q

    def resolve_live_tier(self, tier: str, exclude: set[str] | None = None) -> str:
        exclude = exclude or set()
        live = set(self.get_live_models())
        candidates: list[str] = []
        preferred = self.tiers.get(tier)
        if preferred:
            candidates.append(preferred)
        for fb in TIER_FALLBACKS.get(tier, []):
            if fb not in candidates:
                candidates.append(fb)

        for cand in candidates:
            if cand in exclude:
                continue
            if not live or cand in live:
                return cand

        for fb in TIER_FALLBACKS["smart"]:
            if fb not in exclude and (not live or fb in live):
                return fb
        return preferred or "nvidia/nemotron-3.5-super-vl-120b-a12b"

    def route(
        self,
        prompt: str,
        mode: str,
        manual_model: str,
        effort: str = "medium",
        last_tier: str = "",
        has_history: bool = False,
        attached_chars: int = 0,
        images_enabled: bool = True,
    ) -> RouteDecision:
        t0 = time.monotonic()

        stripped = prompt.strip()
        for prefix, tier in (("@fast ", "fast"), ("@smart ", "smart"), ("@heavy ", "heavy"), ("@vision ", "vision"), ("@ui ", "ui")):
            if stripped.lower().startswith(prefix) or stripped.lower() == prefix.strip():
                chosen_tier = "smart" if (tier == "vision" and not images_enabled) else tier
                return RouteDecision(chosen_tier, self.resolve_live_tier(chosen_tier), "explicit @tier", (time.monotonic() - t0) * 1000)

        if mode in ("fast", "smart", "heavy", "vision", "ui"):
            chosen_tier = "smart" if (mode == "vision" and not images_enabled) else mode
            return RouteDecision(chosen_tier, self.resolve_live_tier(chosen_tier), f"locked:{mode}", (time.monotonic() - t0) * 1000)

        if mode == "manual":
            return RouteDecision("manual", self.resolve_model_name(manual_model), "manual model", (time.monotonic() - t0) * 1000)

        if images_enabled and not NO_VISION_PHRASES.search(prompt) and VISION_KEYWORDS.search(prompt):
            return RouteDecision("vision", self.resolve_live_tier("vision"), "desktop vision/GUI", (time.monotonic() - t0) * 1000)

        if HEAVY_KEYWORDS.search(prompt) or len(prompt) + attached_chars > 3000:
            return RouteDecision("heavy", self.resolve_live_tier("heavy"), "deep/large context", (time.monotonic() - t0) * 1000)

        if UI_KEYWORDS.search(prompt):
            return RouteDecision("ui", self.resolve_live_tier("ui"), "UI/UX design", (time.monotonic() - t0) * 1000)

        if effort == "low" and len(prompt) + attached_chars < 2500 and not HEAVY_KEYWORDS.search(prompt):
            return RouteDecision("fast", self.resolve_live_tier("fast"), "effort:low", (time.monotonic() - t0) * 1000)

        if effort == "high" and (SMART_KEYWORDS.search(prompt) or attached_chars > 0):
            return RouteDecision("smart", self.resolve_live_tier("smart"), "effort:high", (time.monotonic() - t0) * 1000)

        if has_history and last_tier in ("vision", "smart", "heavy", "ui") and len(stripped) < 90 and not FAST_GREETING.match(stripped) and not NO_VISION_PHRASES.search(prompt):
            use_tier = "smart" if (last_tier == "vision" and not images_enabled) else last_tier
            return RouteDecision(use_tier, self.resolve_live_tier(use_tier), f"follow-up:{use_tier}", (time.monotonic() - t0) * 1000)

        if FAST_GREETING.match(stripped) and not has_history:
            return RouteDecision("fast", self.resolve_live_tier("fast"), "quick query", (time.monotonic() - t0) * 1000)

        if SMART_KEYWORDS.search(prompt) or "```" in prompt or "/" in prompt or "~/" in prompt or attached_chars > 0:
            return RouteDecision("smart", self.resolve_live_tier("smart"), "agent/coding task", (time.monotonic() - t0) * 1000)

        if len(stripped) <= 45 and not has_history:
            return RouteDecision("fast", self.resolve_live_tier("fast"), "short prompt", (time.monotonic() - t0) * 1000)

        try:
            router_model = self.resolve_live_tier("router")
            res = chat_completion(
                api_key=self.api_key,
                base_url=self.base_url,
                model=router_model,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Classify the user prompt into exactly one word: FAST, SMART, UI, or HEAVY.\n"
                            "- FAST: simple Q&A, chat, definitions, short summaries.\n"
                            "- UI: frontend, CSS, HTML, styling, layout, design, components.\n"
                            "- SMART: coding, Linux commands, file edits, web search, browser/terminal/desktop actions.\n"
                            "- HEAVY: large architecture, multi-file system design, deep debugging.\n"
                            "Reply with ONE word only."
                        ),
                    },
                    {"role": "user", "content": prompt[:600]},
                ],
                temperature=0.0,
                max_tokens=8,
                stream=False,
                enable_thinking=False,
                timeout=8,
            )
            u = res.get("usage") or {}
            record_usage(router_model, int(u.get("prompt_tokens", 0)), int(u.get("completion_tokens", 0)), int(u.get("total_tokens", 0)))

            label = res["content"].strip().upper()
            elapsed = (time.monotonic() - t0) * 1000
            if "HEAVY" in label:
                return RouteDecision("heavy", self.resolve_live_tier("heavy"), "ai-routed", elapsed)
            if "UI" in label:
                return RouteDecision("ui", self.resolve_live_tier("ui"), "ai-routed", elapsed)
            if "SMART" in label:
                return RouteDecision("smart", self.resolve_live_tier("smart"), "ai-routed", elapsed)
            return RouteDecision("fast", self.resolve_live_tier("fast"), "ai-routed", elapsed)
        except Exception:
            elapsed = (time.monotonic() - t0) * 1000
            return RouteDecision("smart", self.resolve_live_tier("smart"), "fallback-smart", elapsed)
            
