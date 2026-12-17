"""Seudónimos: HMAC-SHA256 de un identificador con una clave secreta (plan §8).

Con la misma clave, el mismo identificador da siempre el mismo seudónimo; sin ella no se
puede ni invertir ni comprobar a quién pertenece. La clave es un secreto: debe salir del SecretStore.
Solo biblioteca estándar.
"""
from __future__ import annotations

import hashlib
import hmac

LONGITUD_MINIMA_CLAVE = 32  # bytes


def pseudonymize(value: str, key: str, context: str) -> str:
    """`context` separa usos: el mismo valor da seudónimos distintos como usuario y como correo,
    así nadie puede cruzarlos."""
    clave = key.encode()
    if len(clave) < LONGITUD_MINIMA_CLAVE:
        raise ValueError(f"la clave de seudonimización necesita al menos {LONGITUD_MINIMA_CLAVE} bytes")
    if not value or not context:
        raise ValueError("'value' y 'context' no pueden estar vacíos")
    return hmac.new(clave, f"{context}:{value}".encode(), hashlib.sha256).hexdigest()


def user_ref(user_id: str, key: str) -> str:
    """Seudónimo de usuario: lo único que ven los eventos y los demás servicios."""
    return pseudonymize(user_id, key, "user")
