
import logging
import os
import re
from dataclasses import dataclass, field

from pydantic import BaseModel, ValidationError

from ..config import PROJECT_ROOT


class ProviderError(Exception):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class Settings:
    model: str = "gemini-3.8-flash"
    enabled: bool = False
    key: str = field(default="", repr=False)
    timeout: float = 12
    provider: str = "gemini"

    @classmethod
    def load(cls):
        values = {}
        path = PROJECT_ROOT / ".env"
        if path.is_file():
            for line in path.read_text(encoding="utf-8-sig").splitlines():
                name, separator, value = line.strip().partition("=")
                if separator and name in {"GEMINI_API_KEY", "LLM_MODEL", "LLM_ENABLED",
                                          "LLM_TIMEOUT_SECONDS", "LLM_PROVIDER"}:
                    values[name] = value.strip().strip("\"'")
        def get(name, default):
            return os.environ.get(name, values.get(name, default)).strip()

        try:
            timeout = max(2, min(30, float(get("LLM_TIMEOUT_SECONDS", "12"))))
        except ValueError:
            timeout = 12
        model = get("LLM_MODEL", "").strip() or cls.model
        if not re.fullmatch(r"gemini-[a-z0-9.\-]{1,70}", model):
            model = "invalid"
        provider = get("LLM_PROVIDER", "gemini").strip().lower()
        return cls(model, get("LLM_ENABLED", "").lower() in {"true", "1", "yes"},
                   get("GEMINI_API_KEY", "").strip(), timeout, provider)


class GeminiProvider:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.model = settings.model

    @property
    def unavailable(self):
        if not self.settings.enabled or self.settings.provider != "gemini":
            return "disabled"
        if not self.settings.key:
            return "missing_key"
        if self.model == "invalid":
            return "model_unavailable"
        return None

    def generate(self, instructions: str, data: str, schema: type[BaseModel]):
        if self.unavailable:
            raise ProviderError(self.unavailable)
        try:
            from google import genai
            from google.genai import errors, types
            import httpx2
        except ImportError:
            raise ProviderError("sdk_unavailable") from None
        # SDK exception/log messages can contain request metadata. Keep only safe reason codes.
        logging.getLogger("google_genai").setLevel(logging.CRITICAL)
        try:
            with genai.Client(api_key=self.settings.key, vertexai=False, http_options=types.HttpOptions(
                timeout=int(self.settings.timeout * 1000),
                retry_options=types.HttpRetryOptions(attempts=2, initial_delay=0.25,
                    max_delay=0.5, http_status_codes=[500, 502, 503, 504]),
            )) as client:
                response = client.models.generate_content(model=self.model, contents=data,
                    config=types.GenerateContentConfig(system_instruction=instructions,
                        response_mime_type="application/json", response_json_schema=schema.model_json_schema(),
                        max_output_tokens=1200, thinking_config=types.ThinkingConfig(thinking_level="low")))
                return schema.model_validate_json(response.text or "")
        except errors.APIError as error:
            raise ProviderError({
                400: "invalid_request_or_key", 401: "authentication", 403: "permission",
                404: "model_unavailable", 429: "quota", 504: "timeout",
                500: "provider_server_error", 502: "provider_server_error", 503: "provider_http_503",
            }.get(error.code, "provider_unavailable")) from None
        except (httpx2.TimeoutException, TimeoutError):
            raise ProviderError("timeout") from None
        except (ValidationError, ValueError):
            raise ProviderError("malformed_output") from None
        except (httpx2.HTTPError, OSError):
            raise ProviderError("provider_transport_error") from None
