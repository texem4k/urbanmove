# Dependencias añadidas al plan

Dependencias que no estaban en el §1.1 del plan, con su motivo. Ir añadiéndolas a medida que crece el proyecto. `cryptography` solo afecta a Identidad y la decidió su dueño (A); falta comunicárselo al resto.

| Dependencia | Ámbito | Motivo | Comando |
| :--- | :--- | :--- | :--- |
| `cryptography` | `services/identity` | Argon2id para las contraseñas, en lugar de `hashlib.scrypt`. Con una seguridad equivalente según OWASP, cada login tarda unas 5 veces menos y usa menos de la mitad de memoria. Con scrypt, unos 40 logins simultáneos saturaban el servicio. | pip install cryptography |
| `moto[s3,dynamodb,sns]` | Desarrollo (tests de `shared`) | Simula S3, DynamoDB y SNS dentro del proceso para probar los adaptadores AWS sin cuenta. Pendiente de acuerdo de los cuatro (plan §1.1). | pip install "moto[s3,dynamodb,sns]" boto3 pytest |
| `locust` | Desarrollo (`tools/locust/`) | Pruebas de carga de Identidad y Perfiles (plan, tarea de A). No entra en ninguna imagen ni en la CI. Probado con 2.49.0 en Python 3.12. | pip install locust |

## Versiones fijas en los servicios

Los `requirements.txt` de `services/identity` y `services/profiles` fijan cada versión con `==`: las mismas en la CI, en la imagen y en local. `starlette` y `pydantic` también se fijan, aunque las instala `fastapi`: son las que dan forma a la API y al contrato de `contracts/openapi/`, y sin fijarlas pip instalaba otras distintas en cada máquina.

Para subir una versión: cambiarla en el `requirements.txt`, ejecutar `make test` y `python tools/ci/export_openapi.py --check`, y regenerar el contrato si cambia.
