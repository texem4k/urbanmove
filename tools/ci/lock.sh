#!/usr/bin/env bash
# Regenera el requirements.lock de un servicio o de una Lambda: todas las dependencias, también las
# indirectas, con la versión exacta que resuelve pip dentro de la imagen base (Python 3.12, la misma versión
# que el runtime de las Lambdas). La imagen y el zip de la Lambda instalan solo desde el lock.
# Después añade el hash de cada fichero publicado para cada versión (tools/ci/lock_hashes.py), y quien
# instala el lock lo hace con --require-hashes.
#   tools/ci/lock.sh identity profiles               # servicios: services/<nombre>
#   tools/ci/lock.sh lambdas/reservation_expiration  # cualquier otra carpeta, por su ruta
# Usa podman si está, si no docker, y necesita red. Después: pasar los tests y reconstruir las imágenes o el zip.
set -euo pipefail
cd "$(dirname "$0")/../.."
motor=$(command -v podman || command -v docker)
python=${PYTHON:-python3}
base=$(sed -n 's/^FROM \(python:[^ ]*\).*/\1/p' services/identity/Dockerfile)

for destino in "$@"; do
    case "$destino" in
        */*) dir=${destino%/} ;;
        *)   dir="services/$destino" ;;
    esac
    # Las imágenes instalan shared sin descargar nada al construir, y para eso necesitan setuptools.
    # El zip de una Lambda copia shared tal cual: no le hace falta.
    case "$dir" in
        services/*) extra="setuptools==80.9.0" ;;
        *)          extra="" ;;
    esac
    # Primero en un temporal: si el contenedor o PyPI fallan, el lock anterior queda intacto.
    tmp=$(mktemp "$dir/requirements.lock.XXXXXX")
    trap 'rm -f "$tmp"' EXIT
    {
        echo "# Generado con tools/ci/lock.sh desde $dir/requirements.txt: no editar a mano."
        "$motor" run --rm -v "$PWD/$dir/requirements.txt:/req.txt:ro,Z" "$base" sh -c \
            "pip install -q --disable-pip-version-check --root-user-action=ignore -r /req.txt $extra >/dev/null \
             && pip freeze --all | grep -v '^pip=='"
    } > "$tmp"
    "$python" -I tools/ci/lock_hashes.py "$tmp" >/dev/null
    chmod 644 "$tmp"  # mktemp lo crea con 600
    mv "$tmp" "$dir/requirements.lock"
    trap - EXIT
    echo "escrito $dir/requirements.lock"
done
