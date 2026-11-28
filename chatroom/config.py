"""Load and validate human-authored room profiles."""

from dataclasses import dataclass
import os
import re
import tomllib
from urllib.parse import urlsplit

from .tools import TOOLS


@dataclass
class Agent:
    id: str
    label: str
    instructions: str
    model: str
    options: dict
    tools: tuple[str, ...]
    think: bool | str | None


def integer(table, key, default, minimum):
    value = table.get(key, default)
    if type(value) is not int or value < minimum:
        raise ValueError(f"{key} must be an integer >= {minimum}.")
    return value


def nonempty(value, key):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a nonempty string.")
    return value


class Config:
    def __init__(self, path, task_override=None):
        with path.open("rb") as file:
            config = tomllib.load(file)
        room = config.get("room", {})
        self.provider = room.get("provider", "ollama")
        if self.provider not in {"ollama", "openai_compatible"}:
            raise ValueError("room.provider must be ollama or openai_compatible.")
        backend = config.get(self.provider, {})
        self.api_key = None
        default_url = "http://127.0.0.1:11434"
        if self.provider == "openai_compatible":
            default_url = "https://api.openai.com/v1"
            key_env = nonempty(backend.get("api_key_env", "OPENAI_API_KEY"), "api_key_env")
            self.api_key = os.environ.get(key_env)
            if not self.api_key:
                raise ValueError(f"Set {key_env} before starting the API-backed room.")
        self.task = nonempty(
            room.get("task") if task_override is None else task_override, "room.task"
        )
        self.max_tool_rounds = integer(room, "max_tool_rounds", 4, 0)
        self.history_messages = integer(room, "history_messages", 0, 0)
        self.interactive = room.get("interactive", False)
        if type(self.interactive) is not bool:
            raise ValueError("room.interactive must be a boolean.")
        self.url = nonempty(backend.get("url", default_url), f"{self.provider}.url")
        endpoint = urlsplit(self.url)
        if endpoint.scheme not in {"http", "https"} or not endpoint.hostname:
            raise ValueError("The provider URL must be an HTTP(S) server URL.")
        if self.api_key and endpoint.scheme != "https" and endpoint.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("Use HTTPS for a remote API provider.")
        self.timeout = integer(backend, "timeout_seconds", 180, 1)

        self.web_search_available = bool(os.environ.get("OPENROUTER_API_KEY", "").strip())
        self.agents = []
        ids = set()
        for profile in config.get("agents", []):
            agent_id = nonempty(profile.get("id"), "agents.id")
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", agent_id) or agent_id in ids | {"human", "room", "evidence"}:
                raise ValueError(f"Invalid or duplicate agent ID: {agent_id!r}")
            ids.add(agent_id)
            tools = profile.get("tools", [])
            if not isinstance(tools, list) or any(
                not isinstance(name, str) or name not in TOOLS for name in tools
            ):
                raise ValueError(f"{agent_id}: tools must be a list of registered names.")
            think = profile.get("think", backend.get("think"))
            if think is not None and not isinstance(think, (bool, str)):
                raise ValueError(f"{agent_id}: think must be a boolean or string.")
            self.agents.append(Agent(
                id=agent_id,
                label=nonempty(profile.get("label", agent_id), "agents.label"),
                instructions=nonempty(profile.get("instructions"), "agents.instructions"),
                model=nonempty(profile.get("model" if self.provider == "ollama" else "api_model",
                                                 backend.get("model")), "agent model"),
                options={**backend.get("options", {}), **profile.get(
                    "options" if self.provider == "ollama" else "api_options", {}
                )},
                tools=tuple(name for name in dict.fromkeys(tools)
                            if name != "web_search" or self.web_search_available),
                think=think,
            ))
        if not self.agents:
            raise ValueError("Configure at least one [[agents]] profile.")
        legacy_rounds = room.get("max_rounds", room.get("max_turns"))
        default_messages = 10
        if "max_messages" not in room and legacy_rounds is not None:
            default_messages = integer({"rounds": legacy_rounds}, "rounds", 2, 1) * len(self.agents)
        self.max_messages = integer(room, "max_messages", default_messages, 1)
        research = config.get("research", {})
        self.research_enabled = research.get("enabled", bool(research))
        if type(self.research_enabled) is not bool:
            raise ValueError("research.enabled must be a boolean.")
        self.research_lead = research.get("lead", self.agents[0].id)
        if self.research_enabled:
            lead = next((agent for agent in self.agents if agent.id == self.research_lead), None)
            if lead is None or "sec_filing_evidence" not in lead.tools or not self.max_tool_rounds:
                raise ValueError("Research mode needs a lead with the sec_filing_evidence tool enabled.")
            if len(self.agents) < 2 or self.max_messages < len(self.agents):
                raise ValueError("Research mode needs a lead, an analyst, and a reply slot for each.")
