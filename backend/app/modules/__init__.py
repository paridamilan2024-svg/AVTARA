"""AVTARA Pluggable AI Module Registry."""
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter


@dataclass
class AvtaraModule:
    id: str
    name: str
    icon: str
    href: str
    description: str
    status: str = "active"  # "active" | "planned"
    tools: list[str] = field(default_factory=list)
    router: APIRouter | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "icon": self.icon,
            "href": self.href,
            "description": self.description,
            "status": self.status,
            "tools": list(self.tools),
        }


_REGISTRY: dict[str, AvtaraModule] = {}


def register_module(mod: AvtaraModule) -> AvtaraModule:
    _REGISTRY[mod.id] = mod
    return mod


def list_modules() -> list[dict[str, Any]]:
    return [m.to_dict() for m in _REGISTRY.values()]


def list_module_routers() -> list[APIRouter]:
    return [m.router for m in _REGISTRY.values() if m.router is not None]


# Register built-in modules
from . import enterprise_stubs, meeting_ai  # noqa: E402, F401
