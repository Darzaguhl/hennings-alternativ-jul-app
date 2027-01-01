"""Claude, through Anthropic's official Python SDK."""

from django.conf import settings

from ..base import AIError, Completion, Provider

# Models that take the `effort` setting. Older ones reject it, so it is left out for them.
EFFORT_PREFIXES = ("claude-opus-5", "claude-sonnet-5", "claude-haiku-5", "claude-fable", "claude-mythos", "claude-opus-4-8", "claude-opus-4-7", "claude-opus-4-6")


# Models that can be given a second choice if a safety check declines the request.
FALLBACK_PREFIXES = ("claude-opus-5", "claude-sonnet-5-5", "claude-fable")
# Social networks' terms do not allow automated collection, so the web tools may not open them.
BLOCKED_SITES = ["instagram.com", "facebook.com", "tiktok.com", "x.com", "twitter.com", "linkedin.com", "threads.net", "snapchat.com"]


class AnthropicProvider(Provider):
    key = "anthropic"
    label = "Claude (Anthropic)"
    # The default model; a cheaper one (for example claude-haiku-5-5) can be set per event.
    default_model = "claude-opus-5-5"
    api_key_variable = "ANTHROPIC_API_KEY"

    def configured(self) -> bool:
        return bool(settings.ANTHROPIC_API_KEY)

    def complete_json(self, *, system, user, schema, model, base_url, max_tokens, timeout=None, retries=None):
        import anthropic

        client = anthropic.Anthropic(
            api_key=settings.ANTHROPIC_API_KEY, timeout=timeout or 30.0, max_retries=2 if retries is None else retries
        )
        extra = {"output_config": {"effort": "low"}} if model.startswith(EFFORT_PREFIXES) else {}
        try:
            response = client.messages.parse(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_format=schema,
                **extra,
            )
        except anthropic.AuthenticationError:
            raise AIError("provider_error", "Claude avviste nøkkelen. Sjekk ANTHROPIC_API_KEY.")
        except anthropic.NotFoundError:
            raise AIError("provider_error", f"Claude kjenner ikke modellen «{model}».")
        except anthropic.RateLimitError:
            raise AIError("provider_error", "Claude har for mange forespørsler akkurat nå.")
        except (anthropic.APIConnectionError, anthropic.APITimeoutError):
            raise AIError("provider_error", "Fikk ikke kontakt med Claude.")
        except anthropic.APIStatusError as err:
            raise AIError("provider_error", f"Claude svarte med feil ({err.status_code}).")
        if response.stop_reason == "refusal":
            raise AIError("refused", "Claude ville ikke svare på denne teksten.")
        parsed = response.parsed_output
        if parsed is None:
            raise AIError("invalid_output", "Claude ga et svar som ikke passet formatet.")
        usage = response.usage
        return Completion(parsed.model_dump(), response.model, usage.input_tokens, usage.output_tokens)

    def research(self, *, system, user, report_tool, model, max_tokens):
        import anthropic

        client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY, timeout=120.0, max_retries=1)
        # "direct": the results come straight back, so the addresses found can be read off them.
        web = {"allowed_callers": ["direct"], "blocked_domains": BLOCKED_SITES}
        kwargs = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "tools": [
                {"type": "web_search_20260318", "name": "web_search", "max_uses": 8, **web},
                {"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": 5, "max_content_tokens": 6000, **web},
                report_tool,
            ],
        }
        if model.startswith(EFFORT_PREFIXES):
            kwargs["output_config"] = {"effort": "low"}
        if model.startswith(FALLBACK_PREFIXES):
            kwargs.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        messages = [{"role": "user", "content": user}]
        report, seen, texts, tokens_in, tokens_out = None, set(), [], 0, 0
        try:
            for _ in range(4):  # a long search pauses, and is continued where it was
                with client.beta.messages.stream(messages=messages, **kwargs) as stream:
                    response = stream.get_final_message()
                tokens_in += response.usage.input_tokens or 0
                tokens_out += response.usage.output_tokens or 0
                for block in response.content:
                    if block.type == "web_search_tool_result" and isinstance(block.content, list):
                        seen.update(found.url for found in block.content)
                    elif block.type == "web_fetch_tool_result" and block.content.type == "web_fetch_result":
                        seen.add(block.content.url)
                    elif block.type == "text":
                        texts.append(block.text)
                    elif block.type == "tool_use" and block.name == report_tool["name"]:
                        report = dict(block.input)
                if report is not None or response.stop_reason != "pause_turn":
                    break
                messages = messages + [{"role": "assistant", "content": response.content}]
        except anthropic.AuthenticationError:
            raise AIError("provider_error", "Claude avviste nøkkelen. Sjekk ANTHROPIC_API_KEY.")
        except anthropic.NotFoundError:
            raise AIError("provider_error", f"Claude kjenner ikke modellen «{model}».")
        except anthropic.RateLimitError:
            raise AIError("provider_error", "Claude har for mange forespørsler akkurat nå.")
        except (anthropic.APIConnectionError, anthropic.APITimeoutError):
            raise AIError("provider_error", "Fikk ikke kontakt med Claude.")
        except anthropic.APIStatusError as err:
            hint = " Sjekk at nettsøk er slått på i Claude Console, og at modellen kan søke." if err.status_code == 400 else ""
            raise AIError("provider_error", f"Claude svarte med feil ({err.status_code}).{hint}")
        if response.stop_reason == "refusal":
            raise AIError("refused", "Claude ville ikke svare på dette.")
        if report is None:
            text = "".join(texts).strip()
            if not text:
                raise AIError("invalid_output", "Claude ga ikke noe svar. Prøv igjen.")
            report = {"summary": text}
        return Completion({**report, "seen_urls": sorted(seen)}, response.model, tokens_in, tokens_out)

