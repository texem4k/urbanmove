"""Exporta el contrato OpenAPI de los servicios a contracts/openapi/<servicio>.json.

    python tools/ci/export_openapi.py          # los reescribe
    python tools/ci/export_openapi.py --check  # falla si no coinciden con el código (la CI)

El contrato sale del código: si cambia un endpoint, se regenera y el cambio se ve en el PR.
"""
from __future__ import annotations

import argparse
import json
import sys
from importlib import import_module
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(RAIZ), str(RAIZ / "shared")]

# Valores solo para construir la app: no se arranca ni se llama a nada.
_CLAVE = "solo-para-exportar-el-contrato-openapi"
_CLAVE_SERVICIO = "token-de-servicio-solo-para-exportar-el-contrato"
SERVICIOS = {
    "identity": {"BACKEND": "memory", "JWT_SIGNING_KEY": _CLAVE, "PSEUDONYM_KEY": _CLAVE,
                 "SERVICE_TOKEN_KEY": _CLAVE_SERVICIO},
    "profiles": {"BACKEND": "memory", "JWT_SIGNING_KEY": _CLAVE, "SERVICE_TOKEN_KEY": _CLAVE_SERVICIO,
                 "IDENTITY_URL": "http://identity"},
    "reservations": {"BACKEND": "memory", "JWT_SIGNING_KEY": _CLAVE, "EXPIRATION_TOKEN_KEY": _CLAVE_SERVICIO,
                     "AVAILABILITY_URL": "http://availability"},
}


def contrato(servicio: str) -> str:
    app = import_module(f"services.{servicio}.main").build_app(SERVICIOS[servicio])
    return json.dumps(app.openapi(), indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="no escribe; falla si hay diferencias")
    args = parser.parse_args(argv)
    distintos = []
    for servicio in SERVICIOS:
        destino = RAIZ / "contracts" / "openapi" / f"{servicio}.json"
        nuevo = contrato(servicio)
        if args.check:
            if not destino.exists() or destino.read_text(encoding="utf-8") != nuevo:
                distintos.append(str(destino.relative_to(RAIZ)))
        else:
            destino.write_text(nuevo, encoding="utf-8")
            print(f"escrito {destino.relative_to(RAIZ)}")
    if distintos:
        print("No coinciden con el código (ejecuta tools/ci/export_openapi.py): " + ", ".join(distintos),
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
