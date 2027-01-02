#!/usr/bin/env bash
# Genera el zip de una Lambda (runtime python3.12, x86_64) en build/lambdas/<lambda>.zip. Lleva:
# - los .py de lambdas/<lambda>/ en la raíz (el handler de Terraform es handler.lambda_handler);
# - los .py de shared/urbanmove_shared, y nada más de esa carpeta;
# - las dependencias de lambdas/<lambda>/requirements.lock, ya compiladas para Lambda y comprobando sus
#   hashes. boto3 ya lo trae el runtime: solo va si está en el lock.
# Con el mismo árbol de trabajo y la misma versión de Python, dos ejecuciones dan el mismo zip (mismo orden
# y fechas fijas). Necesita red para descargar las dependencias.
#   tools/ci/package_lambda.sh reservation_expiration
#   PYTHON=.venv/bin/python tools/ci/package_lambda.sh reservation_expiration
set -euo pipefail
cd "$(dirname "$0")/../.."
python=${PYTHON:-python}

[ $# -eq 1 ] || { echo "uso: $0 <lambda>" >&2; exit 2; }
lambda=$1
# Solo el nombre de la carpeta: así no se escribe ni se borra nada fuera de build/lambdas.
[[ $lambda =~ ^[a-z0-9_]+$ ]] || { echo "nombre no válido: '$lambda' (p. ej. reservation_expiration)" >&2; exit 2; }
dir="lambdas/$lambda"
[ -f "$dir/handler.py" ] || { echo "no existe $dir/handler.py" >&2; exit 1; }
[ -f "$dir/requirements.lock" ] || { echo "falta $dir/requirements.lock (tools/ci/lock.sh $dir)" >&2; exit 1; }

salida="build/lambdas"
contenido="$salida/$lambda"
rm -rf "$contenido" "$salida/$lambda.zip"
mkdir -p "$contenido"

# Las versiones del runtime, no las de quien ejecuta el script (el .venv local puede ser otra versión de
# Python). --only-binary: nada se compila aquí, así que no puede salir nada para otra plataforma. El
# runtime python3.12 corre sobre Amazon Linux 2023 (glibc 2.34): valen los wheels manylinux hasta 2_28.
if grep -q '^[^#[:space:]]' "$dir/requirements.lock"; then
    "$python" -m pip install --quiet --disable-pip-version-check --no-deps --no-compile --require-hashes \
        --target "$contenido" --implementation cp --python-version 3.12 --only-binary=:all: \
        --platform manylinux_2_28_x86_64 --platform manylinux2014_x86_64 \
        -r "$dir/requirements.lock"
fi
rm -rf "$contenido/bin"  # scripts de consola de las dependencias: la Lambda no los usa

cp "$dir"/*.py "$contenido/"
(cd shared && find urbanmove_shared -name '*.py' -exec cp --parents {} "../$contenido/" \;)

"$python" - "$contenido" "$salida/$lambda.zip" <<'PY'
import os
import sys
import zipfile

raiz, destino = sys.argv[1], sys.argv[2]
rutas = sorted(os.path.join(d, f) for d, _, fs in os.walk(raiz) for f in fs)
with zipfile.ZipFile(destino, "w", zipfile.ZIP_DEFLATED) as zip_:
    for ruta in rutas:
        entrada = zipfile.ZipInfo(os.path.relpath(ruta, raiz), date_time=(1980, 1, 1, 0, 0, 0))
        entrada.external_attr = 0o644 << 16  # lectura para todos: Lambda ejecuta con otro usuario
        entrada.compress_type = zipfile.ZIP_DEFLATED
        with open(ruta, "rb") as f:
            zip_.writestr(entrada, f.read())
PY
echo "escrito $salida/$lambda.zip ($(du -h "$salida/$lambda.zip" | cut -f1))"
