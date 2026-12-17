# Dependencias añadidas al plan

Dependencias que no estaban en el §1.1 del plan, con su motivo. `cryptography` solo afecta a Identidad y la decidió su dueño (A); falta comunicárselo al resto.

| Dependencia | Dónde | Motivo |
| :--- | :--- | :--- |
| `cryptography` | `services/identity` | Argon2id para las contraseñas, en lugar de `hashlib.scrypt`. Con una seguridad equivalente según OWASP, cada login tarda unas 5 veces menos y usa menos de la mitad de memoria. Con scrypt, unos 40 logins simultáneos saturaban el servicio. |
