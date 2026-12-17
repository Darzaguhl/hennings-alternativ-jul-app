"""Claude, through Anthropic's official Python SDK."""

from django.conf import settings

from ..base import AIError, Completion, Provider

# Models that take the `effort` setting. Older ones reject it, so it is left out for them.
EFFORT_PREFIXES = ("claude-opus-5", "claude-sonnet-5", "claude-haiku-5", "claude-fable", "claude-mythos", "claude-opus-4-8", "claude-opus-4-7", "claude-opus-4-6")


class AnthropicProvider(Provider):
    key = "anthropic"
    label = "Claude (Anthropic)"
    # The default model; a cheaper one (for example claude-haiku-5-5) can be set per event.
    default_model = "claude-opus-5-5"
    api_key_variable = "ANTHROPIC_API_KEY"

    def configured(self) -> bool:
        return bool(settings.ANTHROPIC_API_KEY)

    def complete_json(self, *, system, user, schema, model, base_url, max_tokens):
        import anthropic

        client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY, timeout=30.0, max_retries=2)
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
