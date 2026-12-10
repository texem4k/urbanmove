"""SecretStore en memoria. Nunca incluye valores en repr ni en errores."""
from __future__ import annotations

from collections.abc import Mapping


class SecretNotFound(KeyError):
    """El mensaje lleva solo el nombre del secreto, nunca su valor."""


class InMemorySecretStore:
    def __init__(self, secrets: Mapping[str, str] | None = None) -> None:
        self._secrets: dict[str, str] = dict(secrets or {})

    def get(self, name: str) -> str:
        try:
            return self._secrets[name]
        except KeyError:
            raise SecretNotFound(name) from None

    def set(self, name: str, value: str) -> None:
        self._secrets[name] = value

    def __repr__(self) -> str:
        return f"InMemorySecretStore(names={sorted(self._secrets)})"
