"""A small, provider-neutral AI layer.

Anything in the system that wants an AI to read or sort something defines a *task* (api/ai/tasks.py) and
calls `run_task(event, "task_name", context)`. Which AI does the work is a setting on the event (provider,
model, base address), chosen in the dashboard, and the keys live in the server's environment, never in the
database. Providers sit behind one interface (api/ai/providers/): Claude through Anthropic's official SDK,
and any OpenAI-compatible endpoint (OpenAI, Mistral, Azure, a model on your own server).

The rules every task follows:
- the AI is asked for structured output that is validated here, and only ever *suggests*: nothing it says
  changes anything by itself;
- a task states what it sends to the AI (`data_sent`), the dashboard shows it, and the runs are logged
  (task, provider, model, time, tokens, outcome) without the text itself;
- if the AI is off, unconfigured or fails, the caller still works: it just has no suggestion.
"""

from .base import AIError, Completion  # noqa: F401
from .service import run_task  # noqa: F401
