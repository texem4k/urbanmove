# Dependencias añadidas al plan

Dependencias que no estaban en el §1.1 del plan, con su motivo. Ir añadiéndolas a medida que crece el proyecto. `cryptography` solo afecta a Identidad y la decidió su dueño (A); falta comunicárselo al resto.

| Dependencia | Ámbito | Motivo | Comando |
| :--- | :--- | :--- | :--- |
| `cryptography` | `services/identity` | Argon2id para las contraseñas, en lugar de `hashlib.scrypt`. Con una seguridad equivalente según OWASP, cada login tarda unas 5 veces menos y usa menos de la mitad de memoria. Con scrypt, unos 40 logins simultáneos saturaban el servicio. | pip install cryptography |
| `moto[s3,dynamodb,sns]` | Desarrollo (tests de `shared`) | Simula S3, DynamoDB y SNS dentro del proceso para probar los adaptadores AWS sin cuenta. Pendiente de acuerdo de los cuatro (plan §1.1). | pip install "moto[s3,dynamodb,sns]" boto3 pytest |
| `httpx`, `PyJWT` | `lambdas/reservation_expiration` (L1) | El plan (§1.1) dice que las Lambdas usan la biblioteca estándar y `boto3`. `PyJWT` hace falta para firmar el token con `ServiceTokenSigner` de `shared`, el mismo código que lo verifica en Reservas. `httpx` (con anyio, httpcore, h11, idna, certifi y typing_extensions) se podría cambiar por `urllib`, pero así el código es el mismo que en los servicios y el test del TTL llama al Reservas real con su `TestClient`. Unos 650 KB en el zip. Pendiente de comunicárselo al resto. | — (van en el zip: `tools/ci/package_lambda.sh`) |
| `locust` | Desarrollo (`tools/locust/`) | Pruebas de carga de Identidad y Perfiles (plan, tarea de A). No entra en ninguna imagen ni en la CI. Probado con 2.49.0 en Python 3.12. | pip install locust |

## Versiones fijas en los servicios

Los `requirements.txt` de `services/identity`, `services/profiles` y `services/reservations` fijan cada dependencia directa con `==`. `starlette` y `pydantic` también se fijan, aunque las instala `fastapi`: son las que dan forma a la API y al contrato de `contracts/openapi/`.

Al lado, `requirements.lock` fija **todas**, también las indirectas y `setuptools`, con la versión que resuelve pip dentro de la imagen base, y con el **hash** de cada fichero que PyPI publica para esa versión (todos los wheels y el sdist: así vale para la imagen, la CI y el zip de Lambda aunque cada uno elija un wheel distinto). La imagen y la CI instalan solo del lock (`pip install --no-deps --require-hashes`): dos builds del mismo commit dan lo mismo, y si un índice, un mirror o una caché sirven otro contenido, la instalación falla en vez de colarlo. La imagen base también va fijada por digest en los Dockerfile.

Los hashes los añade `tools/ci/lock_hashes.py` (solo biblioteca estándar; consulta la API pública de PyPI) al final de `tools/ci/lock.sh`. También se puede ejecutar solo sobre un lock para recalcularlos sin cambiar ninguna versión. Un `requirements-test.txt` que instale la CI también tiene que llevar hashes: hoy solo incluyen otros locks.

Para subir una versión: cambiarla en el `requirements.txt`, regenerar los locks con `tools/ci/lock.sh identity profiles reservations`, ejecutar `PYTHON=.venv/bin/python tools/ci/run_tests.sh` y `python tools/ci/export_openapi.py --check`, y regenerar el contrato si cambia. Para cambiar la imagen base: el digest en los tres Dockerfile y, después, los locks.

## Lambdas

Igual, con `requirements.txt` y `requirements.lock` en `lambdas/<lambda>/`: hoy solo `reservation_expiration`. El lock se regenera con `tools/ci/lock.sh lambdas/<lambda>`, en la misma imagen `python:3.12-slim`: es la versión del runtime `python3.12`. No lleva `setuptools`, porque el zip copia `shared` tal cual en vez de instalarlo.

`tools/ci/package_lambda.sh <lambda>` instala el lock en el zip para la plataforma de Lambda (Amazon Linux 2023: wheels `manylinux_2_28_x86_64` o anteriores, Python 3.12) aunque quien lo ejecute tenga otra versión de Python, comprobando los hashes, y solo acepta paquetes ya compilados. `boto3` no va en el lock: lo trae el runtime. El job `lambdas` de la CI construye el zip de cada Lambda que tenga lock y lo ejecuta con `tools/ci/smoke_lambda.py`, que tiene una entrada por Lambda con su configuración de prueba.

Si los tests necesitan más de lo que lleva el zip, van en `requirements-test.txt`, que la CI instala después del lock. El de `reservation_expiration` incluye el lock de Reservas, para que el test del TTL arranque Reservas con las versiones de su imagen.
