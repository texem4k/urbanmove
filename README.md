# UrbanMove

Movilidad urbana (bicicletas y patinetes eléctricos) en AWS. Monorepo con 15 servicios FastAPI, Lambdas, apps e infraestructura Terraform.

Estructura: `shared/` (código común), `contracts/`, `services/`, `lambdas/`, `apps/`, `infra/`, `tools/`, `queries/`, `docs/`. Cada servicio sigue la plantilla de `services/_template/`. Propietarios por carpeta en `.github/CODEOWNERS`.

Comandos: ver `Makefile` (`make help`).
