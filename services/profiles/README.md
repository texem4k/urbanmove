# Perfiles

Nombre, correo y teléfono de los usuarios. Es el único servicio con datos personales: los demás, y todos los eventos, usan el seudónimo `user_ref`.

## API

Documentación interactiva en `/docs` con el servicio arrancado. Todo, salvo `/health`, necesita el token de acceso de [Identidad](../identity/README.md).

| Endpoint | Para qué | Quién puede |
| :--- | :--- | :--- |
| `GET /profiles/{user_ref}` | Leer el perfil | El propio usuario y `admin` |
| `PUT /profiles/{user_ref}` | Rellenar o cambiar el perfil completo | Solo el propio usuario |
| `DELETE /profiles/{user_ref}` | Dar de baja. Exige haber iniciado sesión hace menos de 5 minutos | El propio usuario y `admin` |
| `GET /health` | Comprobar que el servicio responde | Cualquiera |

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
| 409 | `concurrent_update` | Repetir la petición: no se ha aplicado nada |
| 409 | `email_unavailable` | Usar otro correo. Si se acaba de liberar por una baja o un cambio, tarda unos segundos |
| 410 | `profile_deactivated` | El usuario se dio de baja |
| 413 | `body_too_large` | La petición supera 16 KB |
| 422 | `invalid_profile`, `invalid_request` | Corregir los datos |
| 429 | `too_many_email_changes` | Hay 10 cambios de correo sin confirmar |
| 500 | `internal_error` | Fallo del servicio: buscar el `X-Correlation-ID` en los logs |
| 503 | `identity_unavailable` | Repetir más tarde: no se ha aplicado nada. Solo afecta al cambio de correo |

## Eventos

| Evento | Sentido | `data` |
| :--- | :--- | :--- |
| `UserRegistered` | Consume | `user_ref`. Crea el perfil vacío |
| `UserProfileUpdated` | Emite | `user_ref`, `updated_fields` (nombres de los campos, nunca sus valores) y, si cambió el correo, `email_change_id` |
| `UserDeactivated` | Emite | `user_ref` |

## Relación con Identidad

Al cambiar el correo, Perfiles llama antes a Identidad para reservarlo. Es una **excepción al plan (§2)**, que solo admite la llamada síncrona de Viajes a Reservas: el correo no puede viajar en eventos, que acaban en el lake, y el usuario debe saber al momento si está ocupado. El proceso completo está en [su README](../identity/README.md#cambio-de-correo).

Como mucho hay 10 llamadas a Identidad a la vez, para que, si se cuelga, el resto de Perfiles siga respondiendo.

## Baja

**No se borra ningún dato.** El perfil se marca como dado de baja (`active`, `deactivated_at`) y conserva los datos personales, pero la API deja de mostrarlos, también a `admin`. El plan (§8) pide anonimizarlo: es una diferencia decidida a propósito.

## Persistencia

Tabla `<RESOURCE_PREFIX>profiles`, que Terraform pasa al servicio en `TABLE_NAME`. Clave `PK` + `SK` (texto), pago por petición, Streams con `NEW_IMAGE` y TTL sobre `ttl`, como todas las tablas (`docs/how_to_use.md`). Sin índices secundarios.

Se escribe con la tabla transaccional de `shared` (`urbanmove_shared.transactions`): cada cambio, con su evento si lo tiene, es una sola transacción.

**Propuesta pendiente de validar con B (tabla) y C (outbox).** Aún no hay adaptador de DynamoDB.

| Elemento | `PK` | `SK` | Atributos |
| :--- | :--- | :--- | :--- |
| Perfil | `PROFILE#<user_ref>` | `PROFILE` | `status` (`ACTIVE` o `DEACTIVATED`), `personal` (JSON, `null` si está vacío), `created_at`, `updated_at`, `deactivated_at` (solo tras la baja), `version` |
| Evento | `OUTBOX#<event_id>` | `EVENT` | El formato de `shared/urbanmove_shared/outbox.py` |

Los datos personales van en un único atributo JSON: así vaciar un campo es una escritura normal, y nadie más lee esta tabla (plan §7.3).

| Operación | Transacción |
| :--- | :--- |
| Crear | `Put` si no existe |
| Editar | `Update` con la condición `version` = la leída, y evento `UserProfileUpdated` |
| Baja | `Update` con la condición `version` = la leída, y evento `UserDeactivated`. Si el perfil no existe, `Put` ya de baja, para que un `UserRegistered` tardío no lo cree. Si ya estaba de baja, nada |
| Leer | Lectura consistente |

## Configuración

| Variable | Obligatoria | Valor por defecto |
| :--- | :--- | :--- |
| `BACKEND` | Sí | — (`memory`; `aws` aún no está implementado) |
| `IDENTITY_URL` | Sí | — |
| `JWT_SIGNING_KEY` | Sí | — La misma que Identidad |
| `TABLE_NAME` | Con `BACKEND=aws` | — |
| `HOST`, `PORT` | No | `127.0.0.1`, `8000`. En un contenedor, `HOST=0.0.0.0` |

Las comunes (`LOG_LEVEL`, `ENVIRONMENT`...) están en `shared/urbanmove_shared/config.py`.

## Arrancar y probar

Desde la raíz del repo, con Identidad arrancada en el puerto 8000 y la misma `JWT_SIGNING_KEY`:

```
python3 -m venv .venv
.venv/bin/pip install -e "shared[test]" -r services/identity/requirements.txt -r services/profiles/requirements.txt
export BACKEND=memory JWT_SIGNING_KEY=clave-solo-para-desarrollo-local-123
PORT=8001 IDENTITY_URL=http://localhost:8000 .venv/bin/python -m services.profiles.main
.venv/bin/python -m pytest services/profiles
```

Los tests necesitan también las dependencias de Identidad, porque `test_with_identity.py` prueba los dos servicios juntos.

## Limitaciones conocidas

- **Todavía no se leen eventos.** Falta el bucle que llame a `consumer.process_batch`, que se hará con el adaptador de SQS. Hasta entonces, el perfil no existe hasta el primer `PUT`, y una baja o un cambio de correo aquí no cambia el login.
- Con `BACKEND=memory`, los perfiles se pierden al parar.
- No queda registro de qué administrador lee o da de baja un perfil ajeno.
