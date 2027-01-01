from dataclasses import dataclass


class AIError(Exception):
    """Why an AI call did not give an answer. `code` is stable; `message` is safe to show an admin."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class Completion:
    data: dict
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None


class Provider:
    """One way of reaching an AI. Subclasses fill in the class attributes and `complete_json`."""

    key = ""
    label = ""
    default_model = ""
    needs_base_url = False
    api_key_variable = ""  # the environment variable the key is read from, for the settings page

    def configured(self) -> bool:
        raise NotImplementedError

    def complete_json(self, *, system, user, schema, model, base_url, max_tokens, timeout=None, retries=None):
        """Ask for an answer shaped like `schema` (a pydantic model class). Returns a Completion whose
        `data` is a dict already validated against it. `user` is the text to send, or a list of content blocks
        (text, and images as Anthropic writes them). Raises AIError."""
        raise NotImplementedError

    def research(self, *, system, user, report_tool, model, max_tokens):
        """Look something up on the web and hand back the findings through `report_tool` (a tool definition). Returns
        a Completion whose `data` is that tool's input plus `seen_urls`, the pages actually found or read. Raises
        AIError; only providers with web search can do it."""
        raise AIError("unsupported", "Nettoppslag virker bare med Claude (Anthropic) som leverandør.")
