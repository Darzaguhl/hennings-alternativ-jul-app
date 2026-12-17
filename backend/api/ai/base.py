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

    def complete_json(self, *, system, user, schema, model, base_url, max_tokens):
        """Ask for an answer shaped like `schema` (a pydantic model class). Returns a Completion whose
        `data` is a dict already validated against it. Raises AIError."""
        raise NotImplementedError
