"""The FinOps agent: a small tool-use loop over read-only tools, model-neutral.

Providers
---------
* anthropic     Claude through the Anthropic API (ANTHROPIC_API_KEY), or any
                endpoint that serves the Anthropic Messages API, set with
                ANTHROPIC_BASE_URL.
* azure-openai  A model deployed in Azure AI Foundry / Azure OpenAI, signed in
                with Entra ID (DefaultAzureCredential), no API key:
                AZURE_OPENAI_ENDPOINT and AZURE_OPENAI_DEPLOYMENT.

Install the extra first:  pip install -e ".[agent]"
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Protocol

from .store import CostStore
from .tools import TOOL_SPECS, FinOpsTools, call_tool

SYSTEM_PROMPT = """You are a FinOps analyst for cloud and developer-tool costs.

Rules:
- Every number you state must come from a tool result in this conversation. Never estimate or invent figures.
- Call get_data_range first if you do not know the dates or dimensions available.
- Say which period a number covers. Use USD with two decimals for small amounts and whole dollars above $1,000.
- You are read-only. Recommend changes, but say they need the owner's approval; never claim anything was changed.
- If the data cannot answer the question, say what is missing.
- Be concise: lead with the answer, then up to five bullets of supporting numbers, then one recommended next step."""


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]


@dataclass
class Turn:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)


class Provider(Protocol):
    def complete(self, system: str, history: list[dict], tools: list[dict]) -> Turn: ...


def tool_schemas() -> list[dict]:
    return [{"name": t.name, "description": t.description, "schema": t.schema} for t in TOOL_SPECS]


# History entries are provider-neutral:
#   {"role": "user", "text": ...}
#   {"role": "assistant", "text": ..., "tool_calls": [ToolCall]}
#   {"role": "tool", "id": ..., "name": ..., "result": {...}}


class AnthropicProvider:
    def __init__(self, model: str | None = None, max_tokens: int = 1500):
        import anthropic

        self.client = anthropic.Anthropic()
        self.model = model or os.environ.get("FINOPS_MODEL", "claude-sonnet-5-5")
        self.max_tokens = max_tokens

    @staticmethod
    def _messages(history: list[dict]) -> list[dict]:
        msgs: list[dict] = []
        for h in history:
            if h["role"] == "user":
                msgs.append({"role": "user", "content": h["text"]})
            elif h["role"] == "assistant":
                content = [{"type": "text", "text": h["text"]}] if h["text"] else []
                content += [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.args}
                            for c in h.get("tool_calls", [])]
                msgs.append({"role": "assistant", "content": content})
            else:
                block = {"type": "tool_result", "tool_use_id": h["id"], "content": json.dumps(h["result"])}
                if msgs and msgs[-1]["role"] == "user" and isinstance(msgs[-1]["content"], list):
                    msgs[-1]["content"].append(block)
                else:
                    msgs.append({"role": "user", "content": [block]})
        return msgs

    def complete(self, system: str, history: list[dict], tools: list[dict]) -> Turn:
        resp = self.client.messages.create(
            model=self.model, max_tokens=self.max_tokens, system=system,
            tools=[{"name": t["name"], "description": t["description"], "input_schema": t["schema"]}
                   for t in tools],
            messages=self._messages(history))
        turn = Turn()
        for block in resp.content:
            if block.type == "text":
                turn.text += block.text
            elif block.type == "tool_use":
                turn.tool_calls.append(ToolCall(block.id, block.name, dict(block.input or {})))
        return turn


class AzureOpenAIProvider:
    def __init__(self, deployment: str | None = None, endpoint: str | None = None,
                 api_version: str = "2024-10-21"):
        from azure.identity import DefaultAzureCredential, get_bearer_token_provider
        from openai import AzureOpenAI

        token = get_bearer_token_provider(DefaultAzureCredential(),
                                          "https://cognitiveservices.azure.com/.default")
        self.client = AzureOpenAI(azure_endpoint=endpoint or os.environ["AZURE_OPENAI_ENDPOINT"],
                                  azure_ad_token_provider=token, api_version=api_version)
        self.deployment = deployment or os.environ["AZURE_OPENAI_DEPLOYMENT"]

    @staticmethod
    def _messages(system: str, history: list[dict]) -> list[dict]:
        msgs: list[dict] = [{"role": "system", "content": system}]
        for h in history:
            if h["role"] == "user":
                msgs.append({"role": "user", "content": h["text"]})
            elif h["role"] == "assistant":
                m: dict = {"role": "assistant", "content": h["text"] or None}
                if h.get("tool_calls"):
                    m["tool_calls"] = [{"id": c.id, "type": "function",
                                        "function": {"name": c.name, "arguments": json.dumps(c.args)}}
                                       for c in h["tool_calls"]]
                msgs.append(m)
            else:
                msgs.append({"role": "tool", "tool_call_id": h["id"], "content": json.dumps(h["result"])})
        return msgs

    def complete(self, system: str, history: list[dict], tools: list[dict]) -> Turn:
        resp = self.client.chat.completions.create(
            model=self.deployment, messages=self._messages(system, history),
            tools=[{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                     "parameters": t["schema"]}} for t in tools])
        msg = resp.choices[0].message
        turn = Turn(text=msg.content or "")
        for c in msg.tool_calls or []:
            turn.tool_calls.append(ToolCall(c.id, c.function.name, json.loads(c.function.arguments or "{}")))
        return turn


def make_provider(name: str) -> Provider:
    if name == "anthropic":
        return AnthropicProvider()
    if name == "azure-openai":
        return AzureOpenAIProvider()
    raise ValueError(f"Unknown provider '{name}'. Use anthropic or azure-openai.")


class FinOpsAgent:
    def __init__(self, store: CostStore, provider: Provider, max_steps: int = 8):
        self.tools = FinOpsTools(store)
        self.provider = provider
        self.max_steps = max_steps
        self.history: list[dict] = []
        self.tool_log: list[dict] = []

    def ask(self, question: str) -> str:
        self.history.append({"role": "user", "text": question})
        for _ in range(self.max_steps):
            turn = self.provider.complete(SYSTEM_PROMPT, self.history, tool_schemas())
            self.history.append({"role": "assistant", "text": turn.text, "tool_calls": turn.tool_calls})
            if not turn.tool_calls:
                return turn.text
            for call in turn.tool_calls:
                result = call_tool(self.tools, call.name, call.args)
                self.tool_log.append({"tool": call.name, "args": call.args})
                self.history.append({"role": "tool", "id": call.id, "name": call.name, "result": result})
        return "I could not finish within the step limit. Try a narrower question."
