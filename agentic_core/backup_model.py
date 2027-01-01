"""An optional second AI provider, used when the main one has no requests left.

Any service with an OpenAI-style API works. Nothing is sent to it until the user puts a key in
.env, and text from their calendar, files, screen or email only if SENTINAL_BACKUP_SHARE_PRIVATE
is also true: agreeing to one company reading it is not agreeing to another."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass

# name -> (address, model used when SENTINAL_BACKUP_MODEL is empty)
PROVIDERS = {
    "openrouter": ("https://openrouter.ai/api/v1", "nvidia/nemotron-3-ultra-550b-a55b:free,nvidia/nemotron-3.5-super-vl:free,z-ai/glm-5.3:free"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai/", "gemini-3.8-flash"),
    "cerebras": ("https://api.cerebras.ai/v1", "gpt-oss-120b"),
}


@dataclass(frozen=True)
class Backup:
    key: str
    model: str
    address: str

    def __repr__(self) -> str:  # never let the key reach a log
        return f"Backup({self.model})"


def _setting(name: str) -> str:
    return os.getenv(f"SENTINAL_BACKUP_{name}", "").strip(" '\"")


def configured() -> Backup | None:
    key = _setting("API_KEY")
    address, model = PROVIDERS.get(_setting("PROVIDER").lower(), ("", ""))
    address, model = _setting("URL") or address, _setting("MODEL") or model
    local = address.startswith(("http://localhost", "http://127.0.0.1"))
    return Backup(key, model, address) if key and model and (address.startswith("https://") or local) else None


def may_read_private() -> bool:
    return _setting("SHARE_PRIVATE").lower() in {"1", "true", "yes"}


def preferred_for_hard() -> bool:
    return _setting("FOR_HARD").lower() in {"1", "true", "yes"}


class BackupClient:
    """The one method of a chat model that the agent uses."""

    def __init__(self, backup: Backup):
        from openai import OpenAI
        self.backup = backup
        self.client = OpenAI(api_key=backup.key, base_url=backup.address, timeout=60, max_retries=0)

    def _messages(self, messages: list) -> list[dict]:
        from langchain_core.messages import convert_to_openai_messages
        converted = convert_to_openai_messages(messages)
        if "googleapis.com" not in self.backup.address:
            return converted
        # Gemini refuses a tool call without the signature it issued. Calls made by the main model
        # have none, and Google documents this value for calls that came from elsewhere.
        signatures = {call_id: extra for message in messages
                      for call_id, extra in (getattr(message, "additional_kwargs", None) or {}).get("signatures", {}).items()}
        for message in converted:
            for call in message.get("tool_calls") or []:
                call["extra_content"] = signatures.get(call["id"]) or {
                    "google": {"thought_signature": "skip_thought_signature_validator"}}
        return converted

    def invoke(self, messages: list, **options):
        from langchain_core.messages import AIMessage
        # OpenRouter tries the next model by itself when one is busy, which free ones often are.
        model, *others = [name.strip() for name in self.backup.model.split(",") if name.strip()]
        if others and "openrouter.ai" in self.backup.address:
            options["extra_body"] = {"models": [model, *others][:3]}
        reply = self.client.chat.completions.create(
            model=model, messages=self._messages(messages), temperature=0, max_tokens=4000, **options)
        if not reply.choices:
            raise ConnectionError("the backup model sent an empty reply")
        message = reply.choices[0].message
        calls, signatures = [], {}
        for call in message.tool_calls or []:
            try:
                arguments = json.loads(call.function.arguments or "{}")
            except ValueError:
                raise ValueError("failed to parse tool call arguments") from None
            if not isinstance(arguments, dict):
                raise ValueError("failed to parse tool call arguments")  # noqa: TRY004 (retried like any malformed call)
            calls.append({"name": call.function.name, "args": arguments, "id": call.id, "type": "tool_call"})
            extra = (call.model_extra or {}).get("extra_content")
            if extra:
                signatures[call.id] = extra
        return AIMessage(content=message.content or "", tool_calls=calls,
                         additional_kwargs={"signatures": signatures} if signatures else {})
