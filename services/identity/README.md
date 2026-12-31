# Identidad

Gestiona el registro, el login, las sesiones y los tokens. Asigna uno de tres roles (usuario, mantenimiento y administración) y es dueña del correo con el que se entra. No guarda datos personales en claro: del correo solo conserva un HMAC. Los datos personales están en [Perfiles](../profiles/README.md).

## API

Documentación interactiva en `/docs` con el servicio arrancado.

| Endpoint | Para qué | Autenticación |
| :--- | :--- | :--- |
| `POST /auth/register` | Crear una cuenta con rol `user` | — |
| `POST /auth/login` | Obtener un token de acceso y otro de refresco | — |
| `POST /auth/refresh` | Renovar el token de acceso | Token de refresco en el cuerpo |
| `POST /auth/sessions/revoke` | Cerrar todas las sesiones: ningún token de refresco anterior sirve ya | Token de acceso |
| `POST /auth/email-changes` | Reservar un correo nuevo y obtener el `change_id`. Solo lo puede llamar Perfiles | Token de acceso del usuario y token de servicio en `X-Service-Token` |
| `GET /health` | Comprobar que el servicio responde. 503 si el consumidor de eventos no funciona | — |

Las cuentas `maintenance` y `admin` no se pueden crear por la API. Las semillas deben usar `IdentityService.register(..., role=...)`.

### Errores

Todos tienen la forma `{"detail": ..., "code": ...}`. Los clientes deben decidir con `code`, no con el texto. Los que no están en la tabla usan el nombre del estado HTTP, como `not_found`.

| Estado | `code` | Qué hacer |
| :--- | :--- | :--- |
| 401 | `invalid_credentials` | Correo o contraseña incorrectos |
| 401 | `invalid_token` | Renovar el token o volver a iniciar sesión |
| 401 | `invalid_service_token` | Solo en `POST /auth/email-changes`: Perfiles está mal configurado (`SERVICE_TOKEN_KEY`) |
| 403 | `wrong_password` | Pedir la contraseña actual |
| 408 | `request_timeout` | La petición tardó más de 10 segundos en llegar |
| 409 | `email_already_registered` | Usar otro correo. Si se acaba de liberar por una baja o un cambio, tarda unos segundos |
| 409 | `concurrent_update` | Repetir la petición: no se ha aplicado nada |
| 413 | `body_too_large` | La petición supera 16 KB |
| 422 | `invalid_email`, `invalid_password`, `invalid_request` | Corregir los datos |
| 429 | `too_many_attempts` | Demasiados intentos con la contraseña equivocada, en el login o al cambiar el correo. Esperar los segundos de `Retry-After` |
| 429 | `too_many_email_changes` | Hay 10 cambios de correo sin confirmar. Se liberan con el siguiente guardado del perfil |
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
| `sv` | Versión de las sesiones de la cuenta (solo en el token de refresco). Si ya no coincide, la sesión está cerrada |
| `iat`, `exp`, `jti` | Emisión, caducidad e identificador |

El token de servicio es otro JWT, firmado con otra clave, `SERVICE_TOKEN_KEY`, que solo tienen Perfiles e Identidad. Lleva `iss` = `urbanmove-profiles`, `type` = `service`, `iat` y `exp`, y se rechaza si vive más de 60 segundos o tiene un `iat` en el futuro. Si no vale, la respuesta es 401 `invalid_service_token`: es un fallo de configuración de Perfiles, no del usuario.

Un token de usuario bien firmado al que le falte `sub` o `auth_time` también se rechaza (401).

## Login y sesiones

- **Límite de intentos:** 5 intentos fallidos en 15 minutos bloquean la cuenta 15 minutos (429 `too_many_attempts`, con `Retry-After`). Cuenta toda comprobación de la contraseña: el login y la del cambio de correo comparten el contador. Cada intento se anota antes de calcular el hash, así que una cuenta bloqueada tampoco gasta CPU, y muchos intentos a la vez no saltan el límite. Una contraseña correcta pone el contador a cero. Los correos que no existen no se cuentan: contarlos crearía un elemento por cada correo inventado.
- **Si un correo existe** se puede averiguar: el registro da 409 y, tras 5 fallos, el login da 429 solo con cuentas que existen. El login tarda lo mismo en ambos casos, pero eso no lo oculta. Ocultarlo de verdad exigiría verificar el correo al registrarse, que el plan no pide.
- **Cerrar sesiones:** `POST /auth/sessions/revoke` sube `session_version` y el refresco rechaza los tokens con otro `sv`. Los tokens de acceso ya emitidos siguen valiendo hasta que caducan (15 minutos como máximo), porque los demás servicios los validan sin preguntar aquí.

## Eventos

Los lee un hilo en segundo plano (`ConsumerWorker` de `shared`) que arranca y para con la app, desde la cola `<RESOURCE_PREFIX>identity`. Todo es idempotente: SQS puede entregar un evento dos veces. Solo se aceptan los que vienen de Perfiles (`source` = `profiles`): los demás se descartan con un aviso en el log.

| Evento | Sentido | `data` |
| :--- | :--- | :--- |
| `UserRegistered` | Emite | `user_ref`, `role` |
| `UserDeactivated` | Consume | `user_ref`. Marca la cuenta como dada de baja |
| `UserProfileUpdated` | Consume | `user_ref`, `profile_version` (la versión del perfil que se editó) y, si el perfil tiene correo, `email_change_id` (el cambio que puso el correo vigente). Activa ese correo y descarta las reservas que ya no pueden confirmarse |

## Cambio de correo

El correo está en dos servicios, así que el cambio tiene un único momento en que se hace efectivo: cuando Perfiles lo guarda.

1. Perfiles reserva el correo aquí, para la versión del perfil que está editando, y recibe el `change_id`. Se comprueban la contraseña y que esté libre, pero el login no cambia. Repetir la reserva con el mismo correo y la misma versión devuelve el mismo `change_id`.
2. Perfiles guarda el correo, el `change_id` y el evento `UserProfileUpdated` en una sola transacción.
3. Al recibir el evento, Identidad activa el correo reservado y libera el anterior.

Si el paso 2 falla, el login no cambia y se puede repetir. La reserva sobra, pero no se queda para siempre: Perfiles solo guarda una vez cada versión del perfil, así que, cuando llega el evento de cualquier guardado posterior (cambie o no el correo), Identidad descarta las reservas de esa versión o anteriores y libera sus correos. Solo queda alguna si no se vuelve a guardar el perfil.

Después del paso 2, la cola entrega el evento hasta que se procese, así que el login tarda unos segundos en aceptar el correo nuevo.

El resultado no depende del orden de los eventos, porque todos llevan el `change_id` del correo vigente. Por ejemplo: se cambia a `b` sobre la versión 1 y a `c` sobre la 2; si el evento de `c` llega primero, se activa `c` y la reserva de `b` se descarta, así que su evento ya no hace nada. Y si sobre la versión 2 solo se cambia el nombre y ese evento llega antes, ya trae el `change_id` de `b` y lo activa.

## Baja

**No se borra ningún dato, salvo el hash de la contraseña.** La cuenta se marca como dada de baja (`active`, `deactivated_at`) y conserva todo lo demás. `password_hash` se vacía: tras la baja nadie lo vuelve a leer y, si la tabla se filtrara, permitiría probar contraseñas sin límite. Deja de poder entrar y de ocupar su correo: la persona puede volver a registrarse, pero será una cuenta nueva con otro `user_ref`.

## Diferencias con el plan

- **Baja (§8):** el plan pide destruir la relación entre la persona y su seudónimo. Aquí se conserva, así que los datos del lake siguen siendo atribuibles a quien se dio de baja.
- **Contraseñas (§1.1):** Argon2id en lugar de scrypt. Motivo en `docs/dependencies.md`.
- **Contratos (§3.2):** se añaden `POST /auth/email-changes` y el consumo de `UserProfileUpdated`.

## Persistencia

Tabla `<RESOURCE_PREFIX>identity`: el nombre sale de `RESOURCE_PREFIX`, como en Mantenimiento. Clave `PK` + `SK` (texto), pago por petición, Streams con `NEW_IMAGE` y TTL sobre `ttl`, como todas las tablas (`docs/how_to_use.md`). Sin índices secundarios.

Se escribe con la tabla transaccional de `shared` (`urbanmove_shared.transactions`): cada cambio, con su evento si lo tiene, es una sola transacción. La misma clase, `adapters/table_repository.py`, vale en memoria y en DynamoDB. Lo que B necesita para crear la tabla está en `docs/infra_owner_a.md`.

| Elemento | `PK` | `SK` | Atributos |
| :--- | :--- | :--- | :--- |
| Cuenta | `ACCOUNT#<user_ref>` | `ACCOUNT` | `role`, `status` (`ACTIVE` o `DEACTIVATED`), `created_at`, `deactivated_at` (solo tras la baja), `user_id`, `email_hash`, `password_hash` (vacío tras la baja), `email_changes` (JSON), `profile_version_seen`, `session_version`, `version` |
| Correo ocupado | `EMAIL#<email_hash>` | `EMAIL` | `user_ref`, `status` (`ACTIVE` o `RELEASED`) |
| Intentos de login | `ATTEMPTS#<user_ref>` | `LOGIN` | `failures`, `window_start`, `blocked_until` (`""` si no hay), `version` |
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
| Login | Leer `EMAIL#` y, si está `ACTIVE`, la cuenta. Lecturas consistentes. Después, anotar el intento con `Update` condicional sobre `version`, y ponerlo a cero si la contraseña es correcta |

Si la transacción se cancela, se vuelve a leer el correo para dar la respuesta: si es de otra cuenta, `email_already_registered`; si no, `concurrent_update`. Las transacciones de DynamoDB no se mezclan entre sí, así que dos altas con el mismo correo nunca ganan las dos.

## Configuración

| Variable | Obligatoria | Valor por defecto |
| :--- | :--- | :--- |
| `BACKEND` | Sí | — (`memory` o `aws`) |
| `JWT_SIGNING_KEY` | Con `aws`. En local, para usarla con otros servicios | En memoria, una aleatoria en cada arranque. Mínimo 32 bytes |
| `PSEUDONYM_KEY` | Con `aws` | En memoria, una aleatoria en cada arranque. Mínimo 32 bytes. **No se puede cambiar nunca** cuando ya hay cuentas: nadie podría volver a entrar |
| `SERVICE_TOKEN_KEY` | Con `aws`. En local, para que Perfiles pueda reservar correos | En memoria, una aleatoria en cada arranque. Mínimo 32 bytes y distinta de `JWT_SIGNING_KEY`. La misma que Perfiles |
| `ACCESS_TOKEN_TTL_SECONDS` | No | 900 (15 minutos). Mayor que 0 y no mayor que la del refresco |
| `REFRESH_TOKEN_TTL_SECONDS` | No | 604800 (7 días) |
| `HOST`, `PORT` | No | `127.0.0.1`, `8000`. La imagen ya trae `HOST=0.0.0.0` |

Las comunes (`RESOURCE_PREFIX`, `AWS_REGION`, `LOG_LEVEL`...) están en `shared/urbanmove_shared/config.py`. Con `aws`, los secretos se rechazan si son los valores públicos de `.env.example`. En AWS llegan como variables de entorno: GitHub Secrets → workflow de despliegue → Terraform → SSM → ECS (`docs/infra_owner_a.md`).

## Arrancar y probar

Desde la raíz del repo:

```
python3 -m venv .venv
.venv/bin/pip install --no-deps -r services/identity/requirements.lock && .venv/bin/pip install -e "shared[test]"
BACKEND=memory .venv/bin/python -m services.identity.main
.venv/bin/python -m pytest services/identity
```

Imagen (desde la raíz; `--format docker` para que conserve el `HEALTHCHECK`):

```
podman build --format docker -f services/identity/Dockerfile -t urbanmove-identity .
podman run --rm -p 8000:8000 -e BACKEND=memory urbanmove-identity
```

Pruebas de carga con `tools/locust/locustfile.py`. El contrato de la API se exporta a `contracts/openapi/identity.json` con `tools/ci/export_openapi.py`; la CI comprueba que esté al día.

## Limitaciones conocidas

- Con `BACKEND=memory`, las cuentas se pierden al parar, y los eventos no llegan de un servicio a otro: cada proceso tiene su propio bus. El recorrido completo lo prueba `services/profiles/tests/test_with_identity.py`.
- Nadie comprueba que el correo sea del usuario.
- Quien conozca un correo puede bloquear esa cuenta 15 minutos a propósito, fallando el login 5 veces.
- Un token de acceso ya emitido sigue valiendo hasta que caduca (15 minutos), aunque la cuenta se dé de baja o se cierren las sesiones.
- Una reserva de correo cuyo perfil no se vuelve a guardar sigue ocupando ese correo hasta el siguiente guardado o la baja de la cuenta. Solo pasa si Perfiles falla entre la reserva y el guardado.
- Se puede averiguar si un correo tiene cuenta (ver «Login y sesiones»).
