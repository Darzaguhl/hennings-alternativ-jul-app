import logging
import time
from dataclasses import dataclass

from .base import AIError
from .providers import PROVIDERS
from .tasks import TASKS

log = logging.getLogger(__name__)


@dataclass
class TaskResult:
    data: dict
    model: str


def _log(event, task, provider_key, model, started, *, ok, code="", completion=None):
    from ..models import AIRun

    AIRun.objects.create(
        event=event,
        task=task,
        provider=provider_key,
        model=(completion.model if completion else model)[:100],
        ok=ok,
        error_code=code,
        duration_ms=int((time.monotonic() - started) * 1000),
        input_tokens=completion.input_tokens if completion else None,
        output_tokens=completion.output_tokens if completion else None,
    )


def run_task(event, task_name, context):
    """Run one task with the AI this event has chosen. Returns a TaskResult (validated, cleaned data), or
    raises AIError: off, not set up, refused, bad answer, or the service failing. Never leaves a task half
    done: a caller treats AIError as «no suggestion»."""
    task = TASKS[task_name]
    provider_key = event.ai_provider
    if provider_key not in PROVIDERS:
        raise AIError("disabled", "AI er slått av for arrangementet.")
    provider = PROVIDERS[provider_key]
    if not provider.configured():
        raise AIError("not_configured", f"Nøkkelen mangler på serveren ({provider.api_key_variable}).")
    model = event.ai_model or task.default_models.get(provider_key) or provider.default_model
    started = time.monotonic()
    try:
        if task.research:
            completion = provider.research(
                system=task.system, user=task.user(context), report_tool=task.report_tool, model=model, max_tokens=task.max_tokens
            )
        else:
            completion = provider.complete_json(
                system=task.system,
                user=task.user(context),
                schema=task.schema,
                model=model,
                base_url=event.ai_base_url,
                max_tokens=task.max_tokens,
                timeout=task.timeout,
                retries=task.retries,
            )
        data = task.clean(completion.data, context)
    except AIError as err:
        _log(event, task_name, provider_key, model, started, ok=False, code=err.code)
        raise
    except Exception:  # noqa: BLE001 -- whatever goes wrong, the caller must still work
        log.warning("AI task %s failed unexpectedly", task_name, exc_info=True)
        _log(event, task_name, provider_key, model, started, ok=False, code="unexpected")
        raise AIError("provider_error", "Noe gikk galt hos AI-tjenesten.")
    _log(event, task_name, provider_key, model, started, ok=True, completion=completion)
    return TaskResult(data, completion.model)
