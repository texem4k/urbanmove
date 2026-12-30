#!/usr/bin/env bash
# Pasa en local todas las baterías de tests, cada una por separado: los servicios tienen archivos de test
# con el mismo nombre y pytest no puede cargarlos juntos. Sigue aunque una falle y al final dice cuáles.
# La CI no lo usa: tiene un job por batería, cada uno con su propio entorno.
#   tools/ci/run_tests.sh                         # con el python del PATH
#   PYTHON=.venv/bin/python tools/ci/run_tests.sh # con el .venv del repo
set -uo pipefail
cd "$(dirname "$0")/../.."
python=${PYTHON:-python}
fallidas=()

for dir in shared services/* lambdas/*; do
    # Sin ningún test_*.py, la batería aún no existe. Con alguno, que pytest no encuentre tests
    # (devuelve 5) es un fallo: p. ej. una configuración rota que no recoge nada.
    [ -n "$(find "$dir/tests" -name 'test_*.py' 2>/dev/null)" ] || continue
    echo "=== $dir"
    "$python" -m pytest -q -p no:cacheprovider "$dir" || fallidas+=("$dir")
done

if [ "${#fallidas[@]}" -gt 0 ]; then
    echo "Fallan: ${fallidas[*]}" >&2
    exit 1
fi
echo "Todo en verde"
