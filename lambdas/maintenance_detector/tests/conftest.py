import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[3]
for ruta in (RAIZ, RAIZ / "shared", RAIZ / "lambdas" / "maintenance_detector"):
    sys.path.insert(0, str(ruta))
