#!/usr/bin/env bash
# Regenera services/<svc>/requirements.lock: todas las dependencias, también las indirectas, con la versión
# exacta que resuelve pip dentro de la imagen base. La imagen instala solo desde el lock.
#   tools/ci/lock.sh identity profiles
# Usa podman si está, si no docker. Después: pasar los tests y reconstruir las imágenes.
set -euo pipefail
cd "$(dirname "$0")/../.."
motor=$(command -v podman || command -v docker)
base=$(sed -n 's/^FROM \(python:[^ ]*\).*/\1/p' services/identity/Dockerfile)
setuptools="setuptools==80.9.0"  # para instalar shared sin descargar nada al construir

for svc in "$@"; do
    {
        echo "# Generado con tools/ci/lock.sh desde services/$svc/requirements.txt: no editar a mano."
        "$motor" run --rm -v "$PWD/services/$svc/requirements.txt:/req.txt:ro,Z" "$base" sh -c \
            "pip install -q --disable-pip-version-check --root-user-action=ignore -r /req.txt $setuptools >/dev/null \
             && pip freeze --all | grep -v '^pip=='"
    } > "services/$svc/requirements.lock"
    echo "escrito services/$svc/requirements.lock"
done
