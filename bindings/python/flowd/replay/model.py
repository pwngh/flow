"""The one route replay has out of the process: the model API.

``AnthropicModel`` wraps the ``anthropic`` SDK (extra ``replay``) with its
own retries off, so every attempt is one counted model call. It is the only
module in ``flowd.replay`` that imports a network client, and that client
is the model SDK.
"""

from __future__ import annotations

# The fields count_tokens takes; the rest of a request is not counted.
_COUNTED = ("model", "system", "messages", "tools", "tool_choice", "thinking", "cache_control")


class AnthropicModel:
    def __init__(self, api_key: str | None = None, base_url: str | None = None):
        import anthropic

        # No retries (each attempt is a counted call) and no redirects (the
        # model endpoint can't send replay to another host).
        self._client = anthropic.Anthropic(
            api_key=api_key, base_url=base_url, max_retries=0,
            http_client=anthropic.DefaultHttpxClient(follow_redirects=False, trust_env=False),
        )

    def create(self, request: dict) -> dict:
        return self._client.messages.create(**request).model_dump(mode="json")

    def count_tokens(self, request: dict) -> int:
        counted = {k: v for k, v in request.items() if k in _COUNTED}
        return self._client.messages.count_tokens(**counted).input_tokens
