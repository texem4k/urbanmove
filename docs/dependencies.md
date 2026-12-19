# Dependencias añadidas al plan

Dependencias que no estaban en el §1.1 del plan, con su motivo. Ir añadiéndolas a medida que crece el proyecto. `cryptography` solo afecta a Identidad y la decidió su dueño (A); falta comunicárselo al resto.

| Dependencia | Ámbito | Motivo | Comando |
| :--- | :--- | :--- | :--- |
| `cryptography` | `services/identity` | Argon2id para las contraseñas, en lugar de `hashlib.scrypt`. Con una seguridad equivalente según OWASP, cada login tarda unas 5 veces menos y usa menos de la mitad de memoria. Con scrypt, unos 40 logins simultáneos saturaban el servicio. | pip install cryptography |
| `moto[s3,dynamodb,sns]` | Desarrollo (tests de `shared`) | Simula S3, DynamoDB y SNS dentro del proceso para probar los adaptadores AWS sin cuenta. Pendiente de acuerdo de los cuatro (plan §1.1). | pip install "moto[s3,dynamodb,sns]" boto3 pytest |
