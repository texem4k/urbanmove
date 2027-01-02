"""Añade a un requirements.lock los hashes sha256 de cada dependencia, sin cambiar ninguna versión.

Para cada línea `paquete==versión` pone los hashes de **todos** los ficheros que PyPI publica para esa
versión (wheels de todas las plataformas y el sdist). Así el mismo lock vale para la imagen, la CI y el zip
de Lambda, aunque cada uno elija un wheel distinto; y con `pip install --require-hashes`, un índice o una
caché que sirva otro contenido hace fallar la instalación en vez de colarse.

    python tools/ci/lock_hashes.py services/identity/requirements.lock [otro.lock ...]

Solo biblioteca estándar. Consulta https://pypi.org/pypi/<paquete>/<versión>/json. Las líneas que no son
`paquete==versión` (comentarios) se dejan igual; los hashes que ya hubiera se recalculan.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import urllib.request
from pathlib import Path

PYPI = "https://pypi.org/pypi/{nombre}/{version}/json"
REQUISITO = re.compile(r"^(?P<nombre>[A-Za-z0-9][A-Za-z0-9._-]*)==(?P<version>[A-Za-z0-9.+!_-]+)\s*(?:\\\s*)?$")
TIMEOUT_SEGUNDOS = 30


def hashes(nombre: str, version: str) -> list[str]:
    with urllib.request.urlopen(PYPI.format(nombre=nombre, version=version), timeout=TIMEOUT_SEGUNDOS) as r:
        datos = json.load(r)
    encontrados = sorted({f["digests"]["sha256"] for f in datos["urls"] if not f.get("yanked")})
    if not encontrados:
        raise SystemExit(f"PyPI no tiene ficheros para {nombre}=={version}")
    return encontrados


def con_hashes(texto: str) -> str:
    salida: list[str] = []
    for linea in texto.splitlines():
        if linea.startswith("    --hash="):  # de una ejecución anterior: se recalculan
            continue
        encontrado = REQUISITO.match(linea)
        if not encontrado:
            salida.append(linea)
            continue
        nombre, version = encontrado["nombre"], encontrado["version"]
        lista = hashes(nombre, version)
        salida.append(f"{nombre}=={version} \\")
        salida.extend(f"    --hash=sha256:{h}" + (" \\" if i < len(lista) - 1 else "") for i, h in enumerate(lista))
    return "\n".join(salida) + "\n"


def main(rutas: list[str]) -> None:
    if not rutas:
        raise SystemExit(__doc__)
    for ruta in map(Path, rutas):
        nuevo = con_hashes(ruta.read_text())
        # Se escribe entero o nada: si PyPI falla a mitad, el lock anterior queda intacto.
        with tempfile.NamedTemporaryFile("w", dir=ruta.parent, delete=False, suffix=".tmp") as tmp:
            tmp.write(nuevo)
        os.chmod(tmp.name, ruta.stat().st_mode)  # el temporal nace con 600
        Path(tmp.name).replace(ruta)
        print(f"hashes en {ruta}")


if __name__ == "__main__":
    main(sys.argv[1:])
