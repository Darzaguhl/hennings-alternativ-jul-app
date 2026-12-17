from .anthropic_provider import AnthropicProvider
from .openai_compatible import OpenAICompatibleProvider

PROVIDERS = {p.key: p for p in (AnthropicProvider(), OpenAICompatibleProvider())}
