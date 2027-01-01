# Perfiles

Gestiona los datos personales del usuario (nombre, correo y teléfono), su validación y la baja lógica. Comprueba los tokens, pero no los emite ni controla sesiones. Para cambiar el correo, pide la reserva a [Identidad](../identity/README.md).

Es el único servicio con datos personales: los demás, y todos los eventos, usan el seudónimo `user_ref`.

## API

Documentación interactiva en `/docs` con el servicio arrancado. Todo, salvo `/health`, necesita el token de acceso de [Identidad](../identity/README.md).

| Endpoint | Para qué | Quién puede |
| :--- | :--- | :--- |
| `GET /profiles/{user_ref}` | Leer el perfil | El propio usuario y `admin` |
| `PUT /profiles/{user_ref}` | Rellenar o cambiar el perfil completo | Solo el propio usuario |
| `DELETE /profiles/{user_ref}` | Dar de baja. Exige haber iniciado sesión hace menos de 5 minutos | El propio usuario y `admin` |
| `GET /health` | Comprobar que el servicio responde. 503 si el consumidor de eventos no funciona | Cualquiera |

`PUT` recibe `full_name`, `email` y, si se quiere, `phone`. Además necesita `current_password` si el correo no es el del login. Al procesar el alta, el perfil se crea vacío, con esos campos a `null`.

### Errores

Todos tienen la forma `{"detail": ..., "code": ...}`. Los clientes deben decidir con `code`, no con el texto. Los que no están en la tabla usan el nombre del estado HTTP, como `not_found`.

| Estado | `code` | Qué hacer |
| :--- | :--- | :--- |
| 401 | `invalid_token` | Renovar el token o volver a iniciar sesión |
| 403 | `forbidden` | El perfil es de otra persona |
| 403 | `wrong_password` | Pedir la contraseña actual |
| 403 | `recent_login_required` | Pedir la contraseña, volver a hacer login y repetir con el token nuevo |
| 404 | `profile_not_found` | El perfil aún no se ha creado. `PUT` lo crea |
| 408 | `request_timeout` | La petición tardó más de 10 segundos en llegar |
| 409 | `concurrent_update` | Repetir la petición: el perfil no ha cambiado |
| 409 | `email_unavailable` | Usar otro correo. Si se acaba de liberar por una baja o un cambio, tarda unos segundos |
| 410 | `profile_deactivated` | El usuario se dio de baja |
| 413 | `body_too_large` | La petición supera 16 KB |
| 422 | `invalid_profile`, `invalid_request` | Corregir los datos |
| 429 | `too_many_attempts` | Demasiados intentos con la contraseña equivocada. Esperar los segundos de `Retry-After` |
| 429 | `too_many_email_changes` | Hay 10 cambios de correo sin confirmar. Se liberan al guardar el perfil sin cambiar el correo |
| 500 | `internal_error` | Fallo del servicio: buscar el `X-Correlation-ID` en los logs |
| 503 | `identity_unavailable` | Repetir más tarde: el perfil no ha cambiado. Solo afecta al cambio de correo |

## Eventos

| Evento | Sentido | `data` |
| :--- | :--- | :--- |
| `UserRegistered` | Consume | `user_ref`. Crea el perfil vacío |
| `UserProfileUpdated` | Emite | `user_ref`, `updated_fields` (nombres de los campos, nunca sus valores), `profile_version` (la versión editada) y, si el perfil tiene correo, `email_change_id` (el cambio de Identidad que puso el correo vigente, cambie o no en esta edición) |
| `UserDeactivated` | Emite | `user_ref` |

Los lee un hilo en segundo plano (`ConsumerWorker` de `shared`) que arranca y para con la app, desde la cola `<RESOURCE_PREFIX>profiles`. Todo es idempotente: SQS puede entregar un evento dos veces. Solo se aceptan los que vienen de Identidad (`source` = `identity`): los demás se descartan con un aviso en el log.

## Relación con Identidad

Al cambiar el correo, Perfiles llama antes a Identidad para reservarlo. Es una **excepción al plan (§2)**, que solo admite la llamada síncrona de Viajes a Reservas: el correo no puede viajar en eventos, que acaban en el lake, y el usuario debe saber al momento si está ocupado. El proceso completo está en [su README](../identity/README.md#cambio-de-correo).

Como mucho hay 10 llamadas a Identidad a la vez, para que, si se cuelga, el resto de Perfiles siga respondiendo.

## Baja

**No se borra ningún dato.** El perfil se marca como dado de baja (`active`, `deactivated_at`) y conserva los datos personales, pero la API deja de mostrarlos, también a `admin`. El plan (§8) pide anonimizarlo: es una diferencia decidida a propósito.

## Auditoría

Cuando un `admin` lee o da de baja el perfil de otra persona, queda una línea en el log con `"message": "audit"`, `admin_ref`, `user_ref`, `action` (`read` o `deactivate`) y `result`: `ok` o el `code` del error, como `profile_not_found`. También cuentan los intentos que fallan. Va por su propio logger (`services.profiles.audit`), con nivel fijo INFO: no desaparece aunque `LOG_LEVEL` sea `WARNING`. Solo lleva seudónimos, nunca datos personales. En CloudWatch se buscan con un filtro sobre `audit`.

## Persistencia

Tabla `<RESOURCE_PREFIX>profiles`: el nombre sale de `RESOURCE_PREFIX`, como en Mantenimiento. Clave `PK` + `SK` (texto), pago por petición, Streams con `NEW_IMAGE` y TTL sobre `ttl`, como todas las tablas (`docs/how_to_use.md`). Sin índices secundarios.

Se escribe con la tabla transaccional de `shared` (`urbanmove_shared.transactions`): cada cambio, con su evento si lo tiene, es una sola transacción. La misma clase, `adapters/table_repository.py`, vale en memoria y en DynamoDB. Lo que B necesita para crear la tabla está en `docs/infra_owner_a.md`.

| Elemento | `PK` | `SK` | Atributos |
| :--- | :--- | :--- | :--- |
| Perfil | `PROFILE#<user_ref>` | `PROFILE` | `status` (`ACTIVE` o `DEACTIVATED`), `personal` (JSON, `null` si está vacío), `email_change_id` (`""` si no hay), `created_at`, `updated_at`, `deactivated_at` (solo tras la baja), `version` |
| Evento | `OUTBOX#<event_id>` | `EVENT` | El formato de `shared/urbanmove_shared/outbox.py` |

Los datos personales van en un único atributo JSON: así vaciar un campo es una escritura normal, y nadie más lee esta tabla (plan §7.3).

| Operación | Transacción |
| :--- | :--- |
| Crear | `Put` si no existe |
| Editar | `Update` con la condición `version` = la leída, y evento `UserProfileUpdated` |
| Baja | `Update` con la condición `version` = la leída, y evento `UserDeactivated`. Si el perfil no existe, `Put` ya de baja, para que un `UserRegistered` tardío no lo cree. Si ya estaba de baja, nada. Si choca con una edición, se vuelve a leer y se repite (hasta 3 veces): la baja no depende de lo editado |
| Leer | Lectura consistente |

## Configuración

| Variable | Obligatoria | Valor por defecto |
| :--- | :--- | :--- |
| `BACKEND` | Sí | — (`memory` o `aws`) |
| `IDENTITY_URL` | Sí | — |
| `JWT_SIGNING_KEY` | Sí | — La misma que Identidad. Mínimo 32 bytes |
| `SERVICE_TOKEN_KEY` | Sí | — La misma que Identidad y distinta de `JWT_SIGNING_KEY`. Con ella firma el token con el que se identifica al reservar correos |
| `HOST`, `PORT` | No | `127.0.0.1`, `8000`. La imagen ya trae `HOST=0.0.0.0` |

Las comunes (`RESOURCE_PREFIX`, `AWS_REGION`, `LOG_LEVEL`...) están en `shared/urbanmove_shared/config.py`. Con `aws`, las claves se rechazan si son los valores públicos de `.env.example`. En AWS llegan como variables de entorno: GitHub Secrets → workflow de despliegue → Terraform → SSM → ECS (`docs/infra_owner_a.md`).

## Arrancar y probar

Desde la raíz del repo, con Identidad arrancada en el puerto 8000 y las mismas `JWT_SIGNING_KEY` y `SERVICE_TOKEN_KEY`:

```
python3 -m venv .venv
.venv/bin/pip install --no-deps -r services/profiles/requirements.lock -r services/profiles/requirements-test.txt && .venv/bin/pip install -e "shared[test]"
export BACKEND=memory JWT_SIGNING_KEY=clave-solo-para-desarrollo-local-123 SERVICE_TOKEN_KEY=token-de-servicio-local-para-pruebas-123
PORT=8001 IDENTITY_URL=http://localhost:8000 .venv/bin/python -m services.profiles.main
.venv/bin/python -m pytest services/profiles
```

Los tests necesitan también las dependencias de Identidad, porque `test_with_identity.py` prueba los dos servicios juntos: van en `requirements-test.txt`, que no entra en la imagen.

Imagen (desde la raíz; `--format docker` para que conserve el `HEALTHCHECK`):

```
podman build --format docker -f services/profiles/Dockerfile -t urbanmove-profiles .
podman run --rm -p 8001:8000 -e BACKEND=memory -e JWT_SIGNING_KEY=... -e SERVICE_TOKEN_KEY=... -e IDENTITY_URL=... urbanmove-profiles
```

Pruebas de carga con `tools/locust/locustfile.py`. El contrato de la API se exporta a `contracts/openapi/profiles.json` con `tools/ci/export_openapi.py`; la CI comprueba que esté al día.

## Limitaciones conocidas

- Con `BACKEND=memory`, los perfiles se pierden al parar, y los eventos no llegan de un servicio a otro: el perfil no existe hasta el primer `PUT`, y una baja o un cambio de correo aquí no cambia el login. El recorrido completo lo prueba `tests/test_with_identity.py`.
