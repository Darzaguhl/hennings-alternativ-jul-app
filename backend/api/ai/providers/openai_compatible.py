"""Any service that speaks the OpenAI chat-completions format: OpenAI itself, Mistral, Azure OpenAI,
OpenRouter, or a model on your own server (Ollama, vLLM, LM Studio). Plain HTTPS with no SDK, so there is
nothing extra to install and any of them works with a base address and a model name."""

import ipaddress
import json
import socket
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings
from pydantic import ValidationError

from ..base import AIError, Completion, Provider


def check_base_url(url):
    """The base address an admin typed in must be a plain https address that points outside our own network:
    this server makes the request, so it must not be aimed at internal services. Raises AIError."""
    parsed = urllib.parse.urlparse(url or "")
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise AIError("bad_base_url", "Adressen må være en https-adresse, for eksempel https://api.openai.com/v1.")
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or 443, proto=socket.IPPROTO_TCP)
    except OSError:
        raise AIError("bad_base_url", "Fant ikke adressen.")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise AIError("bad_base_url", "Adressen peker til et lukket nettverk. Bruk en offentlig adresse.")
    return url.rstrip("/")


def as_openai(content):
    """Text stays text; a list of blocks is rewritten, with images as data addresses."""
    if isinstance(content, str):
        return content
    return [
        {"type": "image_url", "image_url": {"url": f"data:{b['source']['media_type']};base64,{b['source']['data']}"}}
        if b["type"] == "image"
        else {"type": "text", "text": b["text"]}
        for b in content
    ]


class OpenAICompatibleProvider(Provider):
    key = "openai_compatible"
    label = "OpenAI-kompatibel (OpenAI, Mistral, Azure, egen server)"
    default_model = ""
    needs_base_url = True
    api_key_variable = "AI_OPENAI_COMPATIBLE_API_KEY"

    def configured(self) -> bool:
        # A server of your own may need no key, so only the address and model (set per event) matter.
        return True

    def complete_json(self, *, system, user, schema, model, base_url, max_tokens, timeout=None, retries=None):
        if not model:
            raise AIError("not_configured", "Skriv inn modellnavnet.")
        base = check_base_url(base_url)
        body = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": system
                    + "\n\nSvar bare med ett JSON-objekt som følger dette skjemaet:\n"
                    + json.dumps(schema.model_json_schema()),
                },
                {"role": "user", "content": as_openai(user)},
            ],
        }
        headers = {"Content-Type": "application/json"}
        if settings.AI_OPENAI_COMPATIBLE_API_KEY:
            headers["Authorization"] = f"Bearer {settings.AI_OPENAI_COMPATIBLE_API_KEY}"
        request = urllib.request.Request(f"{base}/chat/completions", data=json.dumps(body).encode(), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout or 30) as reply:
                payload = json.load(reply)
        except urllib.error.HTTPError as err:
            raise AIError("provider_error", f"Tjenesten svarte med feil ({err.code}).")
        except (urllib.error.URLError, TimeoutError, ValueError):
            raise AIError("provider_error", "Fikk ikke kontakt med tjenesten.")
        try:
            content = payload["choices"][0]["message"]["content"]
            data = schema.model_validate_json(content).model_dump()
        except (KeyError, IndexError, TypeError, ValidationError, ValueError):
            raise AIError("invalid_output", "Tjenesten ga et svar som ikke passet formatet.")
        usage = payload.get("usage") or {}
        return Completion(data, str(payload.get("model") or model), usage.get("prompt_tokens"), usage.get("completion_tokens"))
