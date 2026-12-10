import re
import time
from dataclasses import dataclass

from .client import chat_completion
from .usage import record_usage

VISION_KEYWORDS = re.compile(
    r"\b(screen|screenshot|desktop|look at|see my|what is on|on my monitor|"
    r"cursor|mouse|click|double click|right click|scroll|drag|type into|"
    r"press key|window|gui|button|icon)\b|@screen\b",
    re.IGNORECASE,
)

SMART_KEYWORDS = re.compile(
    r"\b(code|bug|debug|fix|refactor|implement|build|create|write|edit|patch|"
    r"terminal|shell|bash|script|systemctl|docker|git|python|typescript|rust|c\+\+|"
    r"browser|website|search|scrape|fetch|file|directory|grep|error|traceback|"
    r"exception|install|configure|linux|mint|server|api|database|sql|test)\b|@git\b|@url:",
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
        self.tiers = tiers

    def route(
        self,
        prompt: str,
        mode: str,
        manual_model: str,
        effort: str = "medium",
        last_tier: str = "",
        has_history: bool = False,
        attached_chars: int = 0,
    ) -> RouteDecision:
        t0 = time.monotonic()

        stripped = prompt.strip()
        for prefix, tier in (("@fast ", "fast"), ("@smart ", "smart"), ("@heavy ", "heavy"), ("@vision ", "vision")):
            if stripped.lower().startswith(prefix) or stripped.lower() == prefix.strip():
                return RouteDecision(tier, self.tiers[tier], "explicit @tier", (time.monotonic() - t0) * 1000)

        if mode in ("fast", "smart", "heavy", "vision"):
            return RouteDecision(mode, self.tiers[mode], f"locked:{mode}", (time.monotonic() - t0) * 1000)

        if mode == "manual":
            return RouteDecision("manual", manual_model, "manual model", (time.monotonic() - t0) * 1000)

        # Vision / desktop GUI actions always go to VL model
        if VISION_KEYWORDS.search(prompt):
            return RouteDecision("vision", self.tiers["vision"], "desktop vision/GUI", (time.monotonic() - t0) * 1000)

        # Effort = low biases toward fast model unless heavy files/vision needed
        if effort == "low" and len(prompt) + attached_chars < 2500 and not HEAVY_KEYWORDS.search(prompt):
            return RouteDecision("fast", self.tiers["fast"], "effort:low", (time.monotonic() - t0) * 1000)

        # Large context or heavy architecture keywords -> heavy coder
        if HEAVY_KEYWORDS.search(prompt) or len(prompt) + attached_chars > 3000:
            return RouteDecision("heavy", self.tiers["heavy"], "deep/large context", (time.monotonic() - t0) * 1000)

        # Effort = high biases toward smart/heavy reasoning
        if effort == "high":
            if SMART_KEYWORDS.search(prompt) or attached_chars > 0:
                return RouteDecision("smart", self.tiers["smart"], "effort:high", (time.monotonic() - t0) * 1000)

        # Follow-up continuity: short follow-up after vision/smart stays on same tier
        if has_history and last_tier in ("vision", "smart", "heavy") and len(stripped) < 90 and not FAST_GREETING.match(stripped):
            return RouteDecision(last_tier, self.tiers[last_tier], f"follow-up:{last_tier}", (time.monotonic() - t0) * 1000)

        if FAST_GREETING.match(stripped) and not has_history:
            return RouteDecision("fast", self.tiers["fast"], "quick query", (time.monotonic() - t0) * 1000)

        if SMART_KEYWORDS.search(prompt) or "```" in prompt or "/" in prompt or "~/" in prompt or attached_chars > 0:
            return RouteDecision("smart", self.tiers["smart"], "agent/coding task", (time.monotonic() - t0) * 1000)

        if len(stripped) <= 45 and not has_history:
            return RouteDecision("fast", self.tiers["fast"], "short prompt", (time.monotonic() - t0) * 1000)

        # Stage 2: Ultra-fast LLM router classification
        try:
            router_model = self.tiers.get("router", self.tiers["fast"])
            res = chat_completion(
                api_key=self.api_key,
                base_url=self.base_url,
                model=router_model,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Classify the user prompt into exactly one word: FAST, SMART, or HEAVY.\n"
                            "- FAST: simple Q&A, chat, definitions, short summaries.\n"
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
                return RouteDecision("heavy", self.tiers["heavy"], "ai-routed", elapsed)
            if "SMART" in label:
                return RouteDecision("smart", self.tiers["smart"], "ai-routed", elapsed)
            return RouteDecision("fast", self.tiers["fast"], "ai-routed", elapsed)
        except Exception:
            elapsed = (time.monotonic() - t0) * 1000
            return RouteDecision("smart", self.tiers["smart"], "fallback-smart", elapsed)
            