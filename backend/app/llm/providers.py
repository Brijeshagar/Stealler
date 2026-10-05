"""Ollama JSON chat over an explicit loopback-only, bounded connection."""

import http.client
import ipaddress
import json
import re
import time
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

from app.ingestion.errors import IngestionError
from app.ingestion.fetching import Destination, FetchLimits, PinnedTransport, SafeHttpFetcher, Transport
from app.retrieval.contracts import IntelligenceError


@dataclass(frozen=True)
class LLMRequest:
    system: str
    user: str
    schema: dict


class LLMProvider(Protocol):
    @property
    def identity(self) -> dict[str, str | int | float]: ...
    def generate(self, request: LLMRequest) -> str: ...


def ollama_schema(schema: dict) -> dict:
    """Use structural grammar constraints supported across Ollama versions.

    Nested bounded strings/arrays and regex patterns can fail llama.cpp grammar
    compilation. The full Pydantic schema remains in the prompt and all semantic
    bounds are enforced on the returned JSON; this does not loosen acceptance.
    """
    allowed = {"type", "properties", "required", "additionalProperties", "$defs", "$ref", "items", "enum", "const", "anyOf", "oneOf", "allOf"}
    result = {}
    for key, value in schema.items():
        if key not in allowed:
            continue
        if key in {"properties", "$defs"}:
            value = {name: ollama_schema(item) for name, item in value.items()}
        elif isinstance(value, dict):
            value = ollama_schema(value)
        elif key in {"anyOf", "oneOf", "allOf"}:
            value = [ollama_schema(item) for item in value]
        result[key] = value
    return result


@dataclass(frozen=True)
class OllamaConfig:
    model: str
    base_url: str = "http://127.0.0.1:11434"
    timeout_seconds: float = 120
    context_tokens: int = 8192
    output_tokens: int = 1800
    seed: int = 0

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,199}", self.model) or "cloud" in self.model.lower():
            raise ValueError("Choose an installed local Ollama model, not a cloud model.")
        if not 1 <= self.timeout_seconds <= 300 or not 2048 <= self.context_tokens <= 32768 or not 256 <= self.output_tokens <= 4096:
            raise ValueError("Invalid Ollama timeout or token limits.")
        parts = urlsplit(self.base_url)
        if (parts.scheme != "http" or parts.path not in {"", "/"} or parts.query or parts.fragment
                or parts.username is not None or parts.password is not None or parts.port == 0):
            raise ValueError("Ollama must use a plain loopback HTTP base URL without credentials or a path.")
        host = parts.hostname
        if host != "localhost":
            try:
                if not ipaddress.ip_address(host).is_loopback:
                    raise ValueError
            except (ValueError, TypeError):
                raise ValueError("Ollama connections are restricted to loopback addresses.") from None


class OllamaProvider:
    def __init__(self, config: OllamaConfig, *, transport: Transport | None = None) -> None:
        self.config, self.transport = config, transport or PinnedTransport()

    @property
    def identity(self) -> dict[str, str | int | float]:
        return {"provider": "ollama", "model": self.config.model, "seed": self.config.seed,
                "temperature": 0, "context_tokens": self.config.context_tokens, "output_tokens": self.config.output_tokens}

    def generate(self, request: LLMRequest) -> str:
        body = json.dumps({
            "model": self.config.model, "stream": False, "think": False,
            "messages": [{"role": "system", "content": request.system}, {"role": "user", "content": request.user}],
            "format": ollama_schema(request.schema), "options": {"temperature": 0, "seed": self.config.seed,
                "num_ctx": self.config.context_tokens, "num_predict": self.config.output_tokens},
        }, ensure_ascii=True).encode("utf-8")
        if len(body) > 128 * 1024:
            raise IntelligenceError("llm_input_limit", "The request exceeds the local model request-size limit.")
        parts = urlsplit(self.config.base_url)
        hostname = "127.0.0.1" if parts.hostname == "localhost" else parts.hostname
        address = f"[{hostname}]" if ":" in hostname else hostname
        port = parts.port or 80
        destination = Destination(f"http://{address}:{port}/api/chat", hostname, port, (hostname,))
        limits = FetchLimits(timeout_seconds=self.config.timeout_seconds, total_timeout_seconds=self.config.timeout_seconds,
                             max_response_bytes=1024 * 1024, max_redirects=0)
        deadline = time.monotonic() + limits.total_timeout_seconds
        try:
            # An explicit local-provider boundary, NOT a relaxation of webpage SSRF policy.
            # Reuse existing pinned transport, deadline timer, and bounded response decoding.
            with self.transport.open(destination, limits.timeout_seconds, deadline, method="POST",
                                     headers={"Content-Type": "application/json", "Accept": "application/json"}, body=body) as response:
                if response.status == 404:
                    raise IntelligenceError("llm_model_missing", "Ollama model is unavailable; pull the configured local model first.")
                if response.status != 200:
                    raise IntelligenceError("llm_unavailable", f"Ollama returned HTTP {response.status}; no redirect or cloud fallback was attempted.")
                if (response.getheader("Content-Type") or "").split(";", 1)[0].strip() != "application/json":
                    raise IntelligenceError("llm_invalid_response", "Ollama did not return JSON.")
                payload = json.loads(SafeHttpFetcher(limits)._read_body(response, deadline))
            message = payload["message"]
            content = message["content"]
            if (payload.get("done") is not True or payload.get("done_reason") == "length"
                    or message.get("role") != "assistant" or message.get("tool_calls")
                    or not isinstance(content, str) or not content.strip() or len(content) > 32000):
                raise ValueError
            return content
        except IntelligenceError:
            raise
        except IngestionError as error:
            raise IntelligenceError("llm_" + error.code, "Local Ollama request exceeded a network or response limit.") from None
        except (OSError, http.client.HTTPException):
            raise IntelligenceError("llm_unavailable", "Cannot reach local Ollama; start it and check the configured model.") from None
        except (ValueError, KeyError, TypeError, AttributeError):
            raise IntelligenceError("llm_invalid_response", "Ollama returned an incomplete or unsupported response.") from None
