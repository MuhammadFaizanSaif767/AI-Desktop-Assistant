import re
from dataclasses import dataclass


HIGH_MODEL = "qwen2.5:7b-instruct-q4_K_M"
LIGHT_MODEL = "qwen2.5:3b"


@dataclass(frozen=True)
class RoutingDecision:
    model: str
    reason: str
    category: str
    switch_required: bool


COMPLEX_PATTERNS = (
    r"\b(?:professional|formal|proposal|report|resume|curriculum vitae|\bcv\b|essay|letter|application)\b",
    r"\b(?:debug|refactor|architect|optimize|algorithm|security review|performance review)\b",
    r"\b(?:reason|analy(?:se|ze)|compare|evaluate|plan|strategy|workflow|multi[- ]step)\b",
    r"\b(?:python|javascript|typescript|html|css|sql|powershell|c\+\+|java)\b.*\b(?:debug|fix|build|implement|create|write)\b",
)

EXPLICIT_QUALITY_PATTERNS = (
    r"\b(?:use 7b|use qwen|higher quality|highest quality|best reasoning|deep reasoning|think carefully|do not rush)\b",
)

SIMPLE_PATTERNS = (
    r"\b(?:what is|what's|who is|where is|when is|how many|time|date|weather)\b",
    r"\b(?:open|launch|start|close)\s+(?:the\s+)?(?:notepad|calculator|paint|chrome|edge|explorer|file explorer|browser)\b",
    r"\b(?:create|make)\s+(?:a\s+)?(?:folder|text file|txt file)\b",
    r"^\s*(?:hello|hi|hey|thanks|thank you|good morning|good evening)[.!?\s]*$",
)


def route_model(
    text,
    strategy="balanced",
    override=None,
    active_model=HIGH_MODEL,
):
    low = re.sub(r"\s+", " ", (text or "").strip().lower())
    strategy = (strategy or "balanced").strip().lower()
    if strategy not in {"balanced", "performance", "quality"}:
        strategy = "balanced"

    override = (override or "").strip().lower()
    if override in {"3b", "light", "lightweight", "qwen2.5:3b"}:
        return RoutingDecision(
            LIGHT_MODEL,
            "Per-request override selected Qwen 2.5 3B",
            "override",
            active_model != LIGHT_MODEL,
        )
    if override in {"7b", "quality", "high", "qwen2.5:7b-instruct-q4_k_m"}:
        return RoutingDecision(
            HIGH_MODEL,
            "Per-request override selected Qwen 2.5 7B",
            "override",
            active_model != HIGH_MODEL,
        )

    explicit_quality = any(re.search(pattern, low, re.I) for pattern in EXPLICIT_QUALITY_PATTERNS)
    complex = any(re.search(pattern, low, re.I) for pattern in COMPLEX_PATTERNS)
    action_count = len(set(re.findall(
        r"\b(?:open|launch|start|close|create|make|write|save|edit|update|delete|move|copy|rename|search|click|type|scroll|run|debug|fix|plan|analyze|analyse|compare)\b",
        low,
    )))

    if strategy == "quality":
        category = "advanced reasoning" if complex or action_count >= 2 else "quality conversation"
        return RoutingDecision(
            HIGH_MODEL,
            "Quality Mode uses Qwen 2.5 7B as the primary model",
            category,
            active_model != HIGH_MODEL,
        )

    if strategy == "performance":
        if explicit_quality or (complex and action_count >= 3):
            category = "critical reasoning" if explicit_quality else "complex workflow"
            return RoutingDecision(
                HIGH_MODEL,
                "Performance Mode reserved 7B for an explicitly requested or critical task",
                category,
                active_model != HIGH_MODEL,
            )
        if complex:
            category = "advanced reasoning"
        elif action_count >= 2:
            category = "multi-action command"
        elif any(re.search(pattern, low, re.I) for pattern in SIMPLE_PATTERNS):
            category = "simple task"
        else:
            category = "everyday conversation"
        return RoutingDecision(
            LIGHT_MODEL,
            "Performance Mode prefers Qwen 2.5 3B for fast local execution",
            category,
            active_model != LIGHT_MODEL,
        )

    if explicit_quality or complex or action_count >= 3:
        category = "complex workflow" if action_count >= 3 else ("professional document" if re.search(r"\b(?:document|report|proposal|resume|letter|essay)\b", low) else "advanced reasoning")
        return RoutingDecision(
            HIGH_MODEL,
            "Balanced Mode routed this task to 7B for deeper reasoning",
            category,
            active_model != HIGH_MODEL,
        )

    if action_count >= 2:
        category = "multi-action command"
    elif any(re.search(pattern, low, re.I) for pattern in SIMPLE_PATTERNS):
        category = "simple task"
    else:
        category = "everyday conversation"
    return RoutingDecision(
        LIGHT_MODEL,
        "Balanced Mode uses 3B for everyday conversation and simple tasks",
        category,
        active_model != LIGHT_MODEL,
    )
