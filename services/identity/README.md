# Identidad

Cuentas, contraseñas, roles y tokens. No guarda datos personales: del correo solo conserva un HMAC. Los datos personales están en [Perfiles](../profiles/README.md).

## API

Documentación interactiva en `/docs` con el servicio arrancado.

| Endpoint | Para qué | Autenticación |
| :--- | :--- | :--- |
| `POST /auth/register` | Crear una cuenta con rol `user` | — |
| `POST /auth/login` | Obtener un token de acceso y otro de refresco | — |
| `POST /auth/refresh` | Renovar el token de acceso | Token de refresco en el cuerpo |
| `PUT /auth/email-changes/{change_id}` | Reservar un correo nuevo. Solo lo puede llamar Perfiles | Token de acceso del usuario y token de servicio en `X-Service-Token` |
| `GET /health` | Comprobar que el servicio responde | — |

Las cuentas `maintenance` y `admin` no se pueden crear por la API. Las semillas deben usar `IdentityService.register(..., role=...)`.

### Errores

Todos tienen la forma `{"detail": ..., "code": ...}`. Los clientes deben decidir con `code`, no con el texto. Los que no están en la tabla usan el nombre del estado HTTP, como `not_found`.

| Estado | `code` | Qué hacer |
| :--- | :--- | :--- |
| 401 | `invalid_credentials` | Correo o contraseña incorrectos |
| 401 | `invalid_token` | Renovar el token o volver a iniciar sesión |
| 403 | `wrong_password` | Pedir la contraseña actual |
| 408 | `request_timeout` | La petición tardó más de 10 segundos en llegar |
| 409 | `email_already_registered` | Usar otro correo. Si se acaba de liberar por una baja o un cambio, tarda unos segundos |
| 409 | `concurrent_update` | Repetir la petición: no se ha aplicado nada |
| 413 | `body_too_large` | La petición supera 16 KB |
| 422 | `invalid_email`, `invalid_password`, `invalid_request` | Corregir los datos |
| 429 | `too_many_email_changes` | Hay 10 cambios de correo sin confirmar |
| 500 | `internal_error` | Fallo del servicio: buscar el `X-Correlation-ID` en los logs |

## Tokens

JWT firmados con HS256. Cada servicio los valida por su cuenta con la misma `JWT_SIGNING_KEY`.

| Claim | Valor |
| :--- | :--- |
| `iss` | `urbanmove-identity` |
| `sub` | `user_ref`, el seudónimo del usuario |
| `role` | `user`, `maintenance` o `admin` (solo en el token de acceso) |
| `type` | `access` o `refresh`. **Hay que comprobarlo**, para no aceptar uno de refresco como si fuera de acceso |
| `auth_time` | Cuándo se introdujo la contraseña. Renovar el token no lo cambia: sirve para exigir un login reciente en operaciones delicadas |
| `iat`, `exp`, `jti` | Emisión, caducidad e identificador |

El token de servicio es otro JWT, firmado con la misma clave, con `iss` = `urbanmove-profiles`, `type` = `service` y 60 segundos de vida.

## Eventos

| Evento | Sentido | `data` |
| :--- | :--- | :--- |
| `UserRegistered` | Emite | `user_ref`, `role` |
| `UserDeactivated` | Consume | `user_ref`. Marca la cuenta como dada de baja |
| `UserProfileUpdated` | Consume | `user_ref`, `email_change_id`. Sin `email_change_id` se ignora |

## Cambio de correo

El correo está en dos servicios, así que el cambio tiene un único momento en que se hace efectivo: cuando Perfiles lo guarda.

1. Perfiles reserva el correo aquí. Se comprueban la contraseña y que esté libre, pero el login no cambia.
2. Perfiles guarda el correo y el evento `UserProfileUpdated` en una sola transacción.
3. Al recibir el evento, Identidad activa el correo reservado y libera el anterior.

Si algo falla antes del paso 2, no ha cambiado nada y se puede repetir. Después, la cola entrega el evento hasta que se procese, así que el login tarda unos segundos en aceptar el correo nuevo.

Si dos cambios se cruzan, gana el que se guardó sobre la versión más reciente del perfil, aunque los eventos lleguen al revés. Por ejemplo: se cambia a `b` sobre la versión 1 y a `c` sobre la 2; si el evento de `c` llega primero, se activa `c` y la reserva de `b` se descarta, así que su evento ya no hace nada.

## Baja

**No se borra ningún dato.** La cuenta se marca como dada de baja (`active`, `deactivated_at`) y conserva todo. Deja de poder entrar y de ocupar su correo: la persona puede volver a registrarse, pero será una cuenta nueva con otro `user_ref`.

## Diferencias con el plan

- **Baja (§8):** el plan pide destruir la relación entre la persona y su seudónimo. Aquí se conserva, así que los datos del lake siguen siendo atribuibles a quien se dio de baja.
- **Contraseñas (§1.1):** Argon2id en lugar de scrypt. Motivo en `docs/dependencies.md`.
- **Contratos (§3.2):** se añaden `PUT /auth/email-changes` y el consumo de `UserProfileUpdated`.

## Persistencia

Tabla `<RESOURCE_PREFIX>identity`, que Terraform pasa al servicio en `TABLE_NAME`. Clave `PK` + `SK` (texto), pago por petición, Streams con `NEW_IMAGE` y TTL sobre `ttl`, como todas las tablas (`docs/how_to_use.md`). Sin índices secundarios.

Se escribe con la tabla transaccional de `shared` (`urbanmove_shared.transactions`): cada cambio, con su evento si lo tiene, es una sola transacción.

**Propuesta pendiente de validar con B (tabla) y C (outbox).** Aún no hay adaptador de DynamoDB.

| Elemento | `PK` | `SK` | Atributos |
| :--- | :--- | :--- | :--- |
| Cuenta | `ACCOUNT#<user_ref>` | `ACCOUNT` | `role`, `status` (`ACTIVE` o `DEACTIVATED`), `created_at`, `deactivated_at` (solo tras la baja), `user_id`, `email_hash`, `password_hash`, `email_changes` (JSON), `confirmed_profile_version`, `version` |
| Correo ocupado | `EMAIL#<email_hash>` | `EMAIL` | `user_ref`, `status` (`ACTIVE` o `RELEASED`) |
| Evento | `OUTBOX#<event_id>` | `EVENT` | El formato de `shared/urbanmove_shared/outbox.py` |

- **Unicidad del correo:** la garantiza `EMAIL#`, que existe por cada correo de login o reservado. Un índice secundario no la garantizaría.
- **Nada se borra.** Un correo liberado (baja, cambio o reserva descartada) pasa a `RELEASED`, y quien lo use después lo reutiliza. La cuenta anterior conserva su `email_hash`.
- **Las fechas** van en ISO 8601 UTC. Las reservas, como texto JSON, porque la tabla transaccional solo admite texto y números.

| Operación | Transacción |
| :--- | :--- |
| Alta | `Put` de la cuenta si no existe, ocupar el correo y evento `UserRegistered` |
| Cualquier otro cambio | `Update` de la cuenta con la condición `version` = la leída; ocupar los correos nuevos y liberar los que ya no usa |
| Ocupar un correo | `Put` si no existe, o `Update` que exige `RELEASED` si ya se usó antes |
| Liberar un correo | `Update` a `RELEASED` que exige que siga siendo de esa cuenta |
| Login | Leer `EMAIL#` y, si está `ACTIVE`, la cuenta. Lecturas consistentes |

Si la transacción se cancela, se vuelve a leer el correo para dar la respuesta: si es de otra cuenta, `email_already_registered`; si no, `concurrent_update`. Las transacciones de DynamoDB no se mezclan entre sí, así que dos altas con el mismo correo nunca ganan las dos.

## Configuración

| Variable | Obligatoria | Valor por defecto |
| :--- | :--- | :--- |
| `BACKEND` | Sí | — (`memory`; `aws` aún no está implementado) |
| `JWT_SIGNING_KEY` | Para usarla con otros servicios | Una aleatoria en cada arranque. Mínimo 32 bytes |
| `ACCESS_TOKEN_TTL_SECONDS` | No | 900 (15 minutos) |
| `REFRESH_TOKEN_TTL_SECONDS` | No | 604800 (7 días) |
| `TABLE_NAME` | Con `BACKEND=aws` | — |
| `HOST`, `PORT` | No | `127.0.0.1`, `8000`. En un contenedor, `HOST=0.0.0.0` |

Las comunes (`LOG_LEVEL`, `ENVIRONMENT`...) están en `shared/urbanmove_shared/config.py`.

## Arrancar y probar

Desde la raíz del repo:

```
python3 -m venv .venv
.venv/bin/pip install -e "shared[test]" -r services/identity/requirements.txt httpx
BACKEND=memory .venv/bin/python -m services.identity.main
.venv/bin/python -m pytest services/identity
```

## Limitaciones conocidas

- **Todavía no se leen eventos.** Falta el bucle que llame a `consumer.process_batch`, que se hará con el adaptador de SQS. Hasta entonces, una baja o un cambio de correo en Perfiles no cambia el login. Los tests sí prueban el recorrido completo.
- Con `BACKEND=memory`, las cuentas se pierden al parar.
- Nadie comprueba que el correo sea del usuario.
- No hay límite de intentos de contraseña. Necesita un contador compartido entre copias del servicio.
- Un token de acceso ya emitido sigue valiendo hasta que caduca, aunque la cuenta se dé de baja. No hay forma de cerrar una sesión robada antes de que caduque su token de refresco.
- Una reserva de correo que nunca se confirma sigue ocupando ese correo hasta que se confirme otro cambio o se dé de baja la cuenta.
