"""Static native OpenAI agent models. See developers.openai.com/api/docs/models,
api/docs/pricing and codex/models. Catalog membership does not imply access.
"""

OPENAI_PROVIDERS = frozenset({"openai", "openai-api", "openai-codex"})

# Standard USD per million tokens (input, cached input, output), Codex
# default window. Use a conservative 272k where Codex publishes no default.
_MODELS = {
    # First entry is the fallback for unconfigured sessions.
    "gpt-6.2-sol": (2, 0.10, 10, 500_000),
    "gpt-6.3-astra": (8, 0.40, 40, 272_000),
    "gpt-6.1-terra": (1, 0.05, 5, 272_000),
    "gpt-6-luna": (0.10, 0.01, 0.50, 272_000),
    "gpt-6.2-astra": (8, 0.40, 40, 272_000),
    "gpt-6.1-sol": (2, 0.10, 10, 500_000),
    "gpt-6-astra": (10, 1, 50, 272_000),
}
_EFFORTS = ("low", "medium", "high", "xhigh", "max")


def _catalog(codex):
    result = {}
    for mid, (prompt, cached, output, window) in _MODELS.items():
        limit = {"context": window if codex else 1_050_000, "output": 128_000}
        if not codex and mid.startswith(("gpt-6.2-", "gpt-6.3-")):
            limit["input"] = 922_000
        result[mid] = {
            "family": "gpt-6",
            "limit": limit,
            "reasoning": True,
            "efforts": ("none", *_EFFORTS) if mid.endswith(("-terra", "-luna")) else _EFFORTS,
            "tool_call": True,
            "attachment": True,
            "structured_output": True,
            "modalities": {"input": ["text", "image"], "output": ["text"]},
            "cost": {}
            if codex
            else {
                "input": prompt,
                "cache_read": cached,
                "cache_write": prompt * 1.25,
                "output": output,
            },
        }
    return result


OPENAI_MODELS = _catalog(False)
CODEX_MODELS = _catalog(True)
_ALIASES = {mid.rsplit("-", 1)[1]: mid for mid in reversed(_MODELS)}


def native_models(provider):
    if provider == "openai-codex":
        return CODEX_MODELS
    return OPENAI_MODELS if provider in OPENAI_PROVIDERS else {}


def normalize_openai_model_id(name):
    """Only rewrite known native names. Leave snapshots and third-party IDs intact."""
    bare = (name or "").strip().lower().replace(":", "/", 1)
    prefix, sep, model = bare.partition("/")
    if sep and prefix in OPENAI_PROVIDERS:
        bare = model
    bare = _ALIASES.get(bare, bare)
    return bare if bare in _MODELS else name
