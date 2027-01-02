# Dependencias añadidas al plan

Dependencias que no estaban en el §1.1 del plan, con su motivo. Ir añadiéndolas a medida que crece el proyecto. `cryptography` solo afecta a Identidad y la decidió su dueño (A); falta comunicárselo al resto.

| Dependencia | Ámbito | Motivo | Comando |
| :--- | :--- | :--- | :--- |
| `cryptography` | `services/identity` | Argon2id para las contraseñas, en lugar de `hashlib.scrypt`. Con una seguridad equivalente según OWASP, cada login tarda unas 5 veces menos y usa menos de la mitad de memoria. Con scrypt, unos 40 logins simultáneos saturaban el servicio. | pip install cryptography |
| `PyJWT` | `lambdas/maintenance_detector` (L2) | El plan (§1.1) dice que las Lambdas usan la biblioteca estándar y `boto3`. Hace falta para firmar el token de servicio con `ServiceTokenSigner` de `shared`, el mismo código que lo verifica en Mantenimiento. Pendiente de comunicárselo al resto. | pip install PyJWT |
| `moto[s3,dynamodb,sns]` | Desarrollo (tests de `shared`) | Simula S3, DynamoDB y SNS dentro del proceso para probar los adaptadores AWS sin cuenta. Pendiente de acuerdo de los cuatro (plan §1.1). | pip install "moto[s3,dynamodb,sns]" boto3 pytest |
| `locust` | Desarrollo (`tools/locust/`) | Pruebas de carga de Identidad y Perfiles (plan, tarea de A). No entra en ninguna imagen ni en la CI. Probado con 2.49.0 en Python 3.12. | pip install locust |

## Versiones fijas en los servicios

Los `requirements.txt` de `services/identity` y `services/profiles` fijan cada dependencia directa con `==`. `starlette` y `pydantic` también se fijan, aunque las instala `fastapi`: son las que dan forma a la API y al contrato de `contracts/openapi/`.

Al lado, `requirements.lock` fija **todas**, también las indirectas y `setuptools`, con la versión que resuelve pip dentro de la imagen base. La imagen y la CI instalan solo del lock (`pip install --no-deps`), así que dos builds del mismo commit dan lo mismo. La imagen base también va fijada por digest en los Dockerfile.

Para subir una versión: cambiarla en el `requirements.txt`, regenerar los locks con `tools/ci/lock.sh identity profiles`, ejecutar `make test` y `python tools/ci/export_openapi.py --check`, y regenerar el contrato si cambia. Para cambiar la imagen base: el digest en los dos Dockerfile y, después, los locks.
