#!/usr/bin/env bash
# Pasa todas las baterías de tests, cada una por separado: los servicios tienen archivos de test con
# el mismo nombre y pytest no puede cargarlos juntos. Sigue aunque una falle y al final dice cuáles.
#   tools/ci/run_tests.sh                         # con el python del PATH (la CI)
#   PYTHON=.venv/bin/python tools/ci/run_tests.sh # en local
set -uo pipefail
cd "$(dirname "$0")/../.."
python=${PYTHON:-python}
fallidas=()

for dir in shared services/* lambdas/*; do
    [ -d "$dir/tests" ] || continue
    echo "=== $dir"
    "$python" -m pytest -q -p no:cacheprovider "$dir"
    estado=$?
    if [ "$estado" -eq 5 ]; then
        echo "(sin tests todavía)"  # pytest devuelve 5 si no encuentra ninguno
    elif [ "$estado" -ne 0 ]; then
        fallidas+=("$dir")
    fi
done

if [ "${#fallidas[@]}" -gt 0 ]; then
    echo "Fallan: ${fallidas[*]}" >&2
    exit 1
fi
echo "Todo en verde"
