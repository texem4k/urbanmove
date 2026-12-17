"""Contraseñas con scrypt, de la biblioteca estándar (plan §1.1)."""
from __future__ import annotations

import hashlib
import hmac
import secrets

# Unos 16 MB por cálculo: caro para quien pruebe contraseñas en masa, asumible en una tarea pequeña.
_N, _R, _P = 2**14, 8, 5


def _derivar(password: str, sal: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode(), salt=sal, n=n, r=r, p=p, dklen=32)


def hash_password(password: str) -> str:
    """Guarda también los parámetros: si se endurecen, los hashes antiguos siguen valiendo."""
    sal = secrets.token_bytes(16)
    return f"scrypt${_N}${_R}${_P}${sal.hex()}${_derivar(password, sal, _N, _R, _P).hex()}"


def verify_password(password: str, guardado: str) -> bool:
    _, n, r, p, sal, esperado = guardado.split("$")
    obtenido = _derivar(password, bytes.fromhex(sal), int(n), int(r), int(p))
    return hmac.compare_digest(obtenido, bytes.fromhex(esperado))
