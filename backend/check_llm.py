
from typing import Literal

from pydantic import BaseModel

from .agents.provider import GeminiProvider, ProviderError, Settings


class Probe(BaseModel):
    status: Literal["ready"]


def main():
    provider = GeminiProvider(Settings.load())
    try:
        provider.generate("Return a JSON object with status ready.", "Synthetic connectivity check.", Probe)
    except ProviderError as error:
        print(f"Gemini connectivity FAILED. Model {provider.model}. Status {error.reason}.")
        return 1
    print(f"Gemini connectivity OK. Model {provider.model}. Valid structured response received.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
