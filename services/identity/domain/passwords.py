"""Contraseñas con Argon2id.

El plan (§1.1) decía scrypt. Se cambió porque, con una seguridad equivalente según OWASP, Argon2id
tarda unas 5 veces menos y usa menos de la mitad de memoria: con scrypt, 40 logins a la vez
saturaban el servicio. Ver docs/dependencies.md.
"""
from __future__ import annotations

import os
import unicodedata

from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

# Uno de los juegos de parámetros que recomienda OWASP
_MEMORIA_KIB, _ITERACIONES, _HILOS = 7168, 5, 1


def hash_password(password: str) -> str:
    """El resultado incluye sal y parámetros: si se endurecen, los hashes antiguos siguen valiendo."""
    kdf = Argon2id(salt=os.urandom(16), length=32, iterations=_ITERACIONES, lanes=_HILOS, memory_cost=_MEMORIA_KIB)
    return kdf.derive_phc_encoded(_bytes(password))


def verify_password(password: str, guardado: str) -> bool:
    try:
        Argon2id.verify_phc_encoded(_bytes(password), guardado)
    except InvalidKey:
        return False
    return True


def _bytes(password: str) -> bytes:
    """NFC: una misma letra con tilde puede llegar codificada de dos formas, según el teclado."""
    return unicodedata.normalize("NFC", password).encode()
