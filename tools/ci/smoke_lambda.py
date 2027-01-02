"""Ejecuta una Lambda desde su zip descomprimido, como lo hace AWS: solo con lo que lleva el zip.

    python -I tools/ci/smoke_lambda.py <lambda> <carpeta del zip descomprimido>

Importa `handler` desde esa carpeta (como /var/task) y, si la Lambda está en PRUEBAS, llama a
`lambda_handler` con BACKEND=aws y una configuración falsa: tiene que configurarse entera (los imports que
hace al configurarse también) y fallar al llamar a donde no escucha nadie, con el error esperado. Sin
entrada en PRUEBAS, solo se comprueba que se importa. Lo usa el job `lambdas` de la CI.
"""
from __future__ import annotations

import os
import secrets
import sys

# lambda -> (variables, nombre de la excepción con la que tiene que fallar al llamar)
PRUEBAS = {
    "reservation_expiration": (
        {"EXPIRATION_TOKEN_KEY": secrets.token_hex(32), "RESERVATIONS_URL": "http://127.0.0.1:9"},
        "ExpirationFailed",
    ),
}


def main(nombre: str, carpeta: str) -> None:
    sys.path.insert(0, os.path.abspath(carpeta))
    import handler  # noqa: PLC0415 - desde la carpeta del zip, no desde el repo

    if nombre not in PRUEBAS:
        print(f"{nombre}: se importa (sin prueba de ejecución)")
        return
    variables, esperada = PRUEBAS[nombre]
    os.environ.update({"BACKEND": "aws", "ENVIRONMENT": "ci", **variables})
    try:
        handler.lambda_handler({}, None)
    except Exception as exc:  # noqa: BLE001 - se comprueba cuál es
        if type(exc).__name__ != esperada:
            raise
        print(f"{nombre}: se configura y falla al llamar, como se espera ({exc})")
    else:
        sys.exit(f"{nombre}: no debería haber podido llamar")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])
