# Reservas

Gestiona las reservas de vehículos: crearlas, confirmarlas, cancelarlas y caducarlas. Impide que dos personas reserven el mismo vehículo a la vez. Para saber si un vehículo está disponible, y de qué tipo y zona es, pregunta a Disponibilidad. Solo conoce a los usuarios por su seudónimo (`user_ref`), que saca del token.

## Estados

`PENDING → CONFIRMED → COMPLETED`, y `CANCELLED` o `EXPIRED` desde `PENDING` o `CONFIRMED` (plan §3.2).

- **Plazo:** una reserva `PENDING` caduca `RESERVATION_TTL_SECONDS` después de crearse (60 s por defecto, el de la demo). Al confirmarla, el plazo vuelve a empezar: es el tiempo para llegar al vehículo. Las dos caducan, así que ningún vehículo queda bloqueado para siempre.
- **Pasado el plazo**, la reserva ya no admite acciones del usuario (`reservation_expired`), aunque aún no conste como `EXPIRED`. La marcan la Lambda L1, que llama a `POST /reservations/expire-due` cada minuto, o la siguiente reserva del mismo vehículo, lo que ocurra antes (ver «Doble reserva»).
- **`COMPLETED`** llega con el evento `RideStarted` de Viajes. No mira el plazo: el evento puede llegar después de que venza.

## API

Documentación interactiva en `/docs` con el servicio arrancado. Todo, salvo `/health` y `expire-due`, necesita el token de acceso de [Identidad](../identity/README.md).

| Endpoint | Para qué | Quién puede |
| :--- | :--- | :--- |
| `POST /reservations` | Reservar un vehículo (`{"vehicle_id": ...}`) | Solo `user` |
| `GET /reservations` | Las reservas propias, las más recientes primero (`?limit=`, de 1 a 50) | Cualquier usuario, solo las suyas |
| `GET /reservations/{id}` | Leer una reserva | Quien la hizo |
| `POST /reservations/{id}/confirm` | Confirmar una reserva `PENDING` | Quien la hizo |
| `DELETE /reservations/{id}` | Cancelar una reserva activa. Repetirla no falla | Quien la hizo |
| `POST /reservations/expire-due` | Caducar las reservas vencidas, como mucho 500 por llamada y parando a los 10 s (`PLAZO_EXPIRACION` en `api.py`, por debajo de lo que L1 espera la respuesta); las demás, en la siguiente | Solo L1, con su token de servicio en `X-Service-Token` |
| `GET /health` | Comprobar que el servicio responde. 503 si el consumidor de eventos no funciona | Cualquiera |

La reserva de otra persona responde 404, no 403: así no se revela que existe.

### Errores

Todos tienen la forma `{"detail": ..., "code": ...}`. Los clientes deben decidir con `code`, no con el texto.

| Estado | `code` | Qué hacer |
| :--- | :--- | :--- |
| 401 | `invalid_token` | Renovar el token o volver a iniciar sesión |
| 401 | `invalid_service_token` | Solo en `expire-due`: L1 y Reservas no tienen la misma `EXPIRATION_TOKEN_KEY` |
| 403 | `forbidden` | Solo los usuarios finales pueden reservar |
| 404 | `reservation_not_found` | No existe o es de otra persona |
| 404 | `vehicle_not_found` | El vehículo no existe en Disponibilidad |
| 409 | `vehicle_not_available` | No está disponible, no está aparcado o alguien lo reservó antes. Elegir otro |
| 409 | `reservation_not_active` | La reserva ya terminó o no está en el estado que pide la acción |
| 409 | `reservation_expired` | Pasó el plazo. Hacer otra reserva |
| 409 | `concurrent_update` | Repetir la petición: la reserva no ha cambiado |
| 422 | `invalid_request` | Corregir la petición |
| 500 | `internal_error` | Fallo del servicio: buscar el `X-Correlation-ID` en los logs |
| otros | el nombre del estado HTTP (`not_found`, `method_not_allowed`...) | Los genera FastAPI, p. ej. para una ruta que no existe |
| 503 | `availability_unavailable` | Disponibilidad no responde. Repetir pasados los segundos de `Retry-After`: no se ha reservado nada |

## Eventos

Todos, salvo `ReservationRejected`, llevan `reservation_id`, `vehicle_id`, `vehicle_type`, `zone_id` y `user_ref` (plan §3.3: la analítica no consulta tablas operacionales). Los de una reserva activa (`VehicleReserved` y `ReservationConfirmed`) llevan además `expires_at`, en UTC y redondeado a segundos (`2026-01-01T00:01:00Z`, el formato del `timestamp` de los eventos); la tabla lo guarda con microsegundos.

| Evento | Sentido | Topic | Cuándo |
| :--- | :--- | :--- | :--- |
| `VehicleReserved` | Emite | `domain` | Al crear. Disponibilidad pasa el vehículo a `RESERVED` |
| `ReservationConfirmed` | Emite | `domain` | Al confirmar. Disponibilidad no cambia nada: solo va al lake |
| `ReservationCancelled` | Emite | `domain` | Al cancelar. El vehículo vuelve a `AVAILABLE` |
| `ReservationExpired` | Emite | `domain` | Al caducar (L1, o la siguiente reserva del vehículo). El vehículo vuelve a `AVAILABLE` |
| `ReservationRejected` | Emite | `interactions` | Al rechazar una reserva: `vehicle_id`, `vehicle_type`, `zone_id` (`null` si el vehículo no está aparcado), `vehicle_state` y `reason` (`vehicle_not_available` o `already_reserved`). **Sin `user_ref` ni `reservation_id`**: es demanda no atendida, para la analítica (plan §9). Se publica directamente en SNS, sin outbox: no cambia ningún estado, así que no hay transacción en la que guardarlo. Si SNS falla, se pierde (queda en el log) y el usuario recibe igualmente su 409 |
| `RideStarted` | Consume | — | Ver abajo |

**`RideStarted` (contrato con Viajes):** si trae `reservation_id`, tiene que traer también `vehicle_id` y `user_ref`, los del viaje. Si coinciden con los de la reserva y está confirmada, pasa a `COMPLETED` y libera el cerrojo. Si no coinciden, no se toca y queda un aviso en el log: es un error de quien lo emitió. Sin `reservation_id` es un viaje sin reserva previa y se ignora. Un `reservation_id` o `vehicle_id` que no sea un UUID, o un `user_ref` que falte, va a la DLQ.

Completar no emite evento: `RideStarted` ya pasa el vehículo a `IN_USE`. Solo se aceptan eventos de Viajes (`source` = `rides`); los demás se descartan con un aviso en el log. Todo es idempotente: SQS puede entregar un evento dos veces.

## Relación con Disponibilidad

Cada reserva pregunta a Disponibilidad (`GET /availability/vehicles/{id}`) por el estado, el tipo y la zona del vehículo. Es una **llamada síncrona que el plan (§2) no contempla**, decidida a propósito: así Reservas siempre ve el estado actual sin mantener una copia. El coste es que, si Disponibilidad está caída, no se puede reservar (503). Para que, si se cuelga, el resto de Reservas siga respondiendo: como mucho 10 llamadas a la vez, 1 s por fase (conectar, cada trozo de la respuesta) y la lectura se corta a los 2 s o a los 4 KB.

La respuesta se valida antes de usarla, porque acaba en la reserva y en los eventos: el mismo `id`, `vehicle_type` `bike` o `scooter`, un `state` con forma de estado (`AVAILABLE`, `IN_USE`...; Disponibilidad puede añadir otros) y `zone_id` UUID o `null`. Si no, 503. Un 404 se toma como que el vehículo no existe: hasta que Disponibilidad lo distinga con un `code`, también lo parecería una ruta mal configurada.

Disponibilidad puede ir unos instantes por detrás de Reservas (se entera de las reservas por eventos). Por eso la protección real contra la doble reserva es el cerrojo propio: si Disponibilidad dice `AVAILABLE` pero el cerrojo está ocupado, gana el cerrojo.

## Doble reserva

Plan §3.3: la reserva y el cerrojo `LOCK#<vehicle_id>` se escriben en la misma transacción, con la condición de que el cerrojo esté libre. De dos peticiones simultáneas, una gana y la otra recibe 409. Lo prueban, en `tests/test_table_repository.py`:
- `test_dos_reservas_simultaneas_del_mismo_vehiculo_solo_gana_una`: 20 hilos a la vez, solo en memoria (moto no admite escrituras desde varios hilos);
- `test_si_otro_ocupa_el_cerrojo_entre_la_lectura_y_la_escritura_gana_el_primero` y `test_si_el_cerrojo_liberado_cambia_entre_la_lectura_y_la_escritura_gana_el_primero`: la misma carrera sin hilos, también con DynamoDB (moto).

**No se borra nada:** al cerrar una reserva, el cerrojo pasa a `RELEASED`, y la siguiente reserva del vehículo lo reutiliza con la condición de que siga `RELEASED` y con la reserva anterior.

**Una vencida no bloquea el vehículo:** si el cerrojo es de una reserva cuyo plazo ya pasó pero que L1 aún no ha marcado, la reserva nueva la caduca en la misma transacción (con su `ReservationExpired`) y se queda el cerrojo. Así el vehículo está libre en cuanto vence, sin esperar a L1. Si L1 la caduca justo a la vez, la reserva nueva vuelve a leer el cerrojo y entra por el camino normal (hasta 3 intentos). L1 sigue haciendo falta para las vencidas que nadie vuelve a reservar: hasta que las marca, Disponibilidad sigue mostrando el vehículo como `RESERVED`.

## Persistencia

Tabla `<RESOURCE_PREFIX>reservations`, como las demás (`docs/how_to_use.md`), **con dos índices globales**. Lo que B necesita para crearla está en `docs/infra_owner_a.md`.

| Elemento | `PK` | `SK` | Atributos |
| :--- | :--- | :--- | :--- |
| Reserva | `RESERVATION#<id>` | `RESERVATION` | `reservation_id`, `user_ref`, `vehicle_id`, `vehicle_type`, `zone_id`, `status`, `created_at`, `expires_at`, `confirmed_at` y `ended_at` (solo cuando tienen valor), `version` |
| Cerrojo | `LOCK#<vehicle_id>` | `LOCK` | `reservation_id`, `status` (`ACTIVE` o `RELEASED`) |
| Evento | `OUTBOX#<event_id>` | `EVENT` | El formato de `shared/urbanmove_shared/outbox.py` |

| Índice | Clave | Para qué |
| :--- | :--- | :--- |
| `reservations-by-user` | `user_ref` + `created_at` | «Mis reservas» |
| `reservations-by-status` | `status` + `expires_at` | Encontrar las vencidas sin recorrer la tabla |

Solo las reservas tienen esos atributos, así que los índices no contienen nada más. Las fechas van en UTC con microsegundos fijos, para que ordenarlas como texto sea ordenarlas por fecha. Las consultas usan `query` de la tabla de `shared` (`urbanmove_shared.transactions`), que en DynamoDB es una `Query` sobre el índice y en memoria recorre los elementos. Los índices de DynamoDB se actualizan unos instantes después de cada escritura: `expire-due` vuelve a leer cada reserva antes de caducarla.

## Configuración

| Variable | Obligatoria | Valor por defecto |
| :--- | :--- | :--- |
| `BACKEND` | Sí | — (`memory` o `aws`) |
| `AVAILABILITY_URL` | Sí | — |
| `JWT_SIGNING_KEY` | Sí | — La misma que Identidad. Mínimo 32 bytes |
| `EXPIRATION_TOKEN_KEY` | Sí | — La misma que L1, y propia de esta pareja: distinta de `JWT_SIGNING_KEY` (Reservas no arranca si coinciden) y de cualquier otra clave, como `SERVICE_TOKEN_KEY`. Con ella L1 se identifica al llamar a `expire-due` |
| `SNS_TOPIC_ARN_DOMAIN`, `SNS_TOPIC_ARN_INTERACTIONS`, `SNS_TOPIC_ARN_PLATFORM` | Con `aws` | — Para publicar `ReservationRejected` (el cliente de `shared` pide los tres) |
| `RESERVATION_TTL_SECONDS` | No | `60` |
| `HOST`, `PORT` | No | `127.0.0.1`, `8000`. La imagen ya trae `HOST=0.0.0.0` |

Las comunes (`RESOURCE_PREFIX`, `AWS_REGION`, `LOG_LEVEL`...) están en `shared/urbanmove_shared/config.py`. Con `aws`, las claves se rechazan si son los valores públicos de `.env.example`.

**Token de L1:** lo firma y lo verifica `shared/urbanmove_shared/service_token.py`, con el emisor `urbanmove-reservation-expiration` (`ISSUER_RESERVATION_EXPIRATION`, en ese mismo módulo). Dura 60 s; se firma uno por llamada.

## Arrancar y probar

Desde la raíz del repo, con Disponibilidad arrancada:

```
.venv/bin/pip install --no-deps -r services/reservations/requirements.lock && .venv/bin/pip install -e "shared[test]"
export BACKEND=memory JWT_SIGNING_KEY=clave-solo-para-desarrollo-local-123 EXPIRATION_TOKEN_KEY=expiracion-local-para-pruebas-1234
PORT=8002 AVAILABILITY_URL=http://localhost:8003 .venv/bin/python -m services.reservations.main
.venv/bin/python -m pytest services/reservations
```

Imagen (desde la raíz; `--format docker` para que conserve el `HEALTHCHECK`):

```
podman build --format docker -f services/reservations/Dockerfile -t urbanmove-reservations .
```

El contrato de la API se exporta a `contracts/openapi/reservations.json` con `tools/ci/export_openapi.py`; la CI comprueba que esté al día.

## Limitaciones conocidas

- **Viaje sin reserva** (plan §3.3): Viajes pedirá a Reservas una reserva ya confirmada. Se diseña con Viajes.
- **Carrera con la caducidad:** si una reserva confirmada se caduca (L1 o una reserva nueva) justo antes de que llegue su `RideStarted`, no se completa (queda en el log) y el cerrojo queda libre con el vehículo en uso. Lo resuelve el diseño de Viajes, que reclamará la reserva a Reservas de forma síncrona antes de empezar el viaje.
- **Durante el viaje el cerrojo está libre:** al completar la reserva se libera, así que mientras dura el viaje solo protege el estado `IN_USE` de Disponibilidad. Se decide con Viajes si el cerrojo sigue ocupado hasta `RideFinished`.
- **«Mis reservas» puede ir unos instantes por detrás** (`GET /reservations`): sale de un índice, que DynamoDB actualiza después de cada escritura. Justo después de confirmar, la lista aún puede mostrar la reserva como `PENDING`. `GET /reservations/{id}` siempre está al día: la app debe usar esa respuesta, o la de la propia acción, para mostrar el estado.
- **Particiones calientes en `reservations-by-status`:** su clave solo tiene unos pocos valores, así que todas las reservas activas caen en dos particiones del índice. DynamoDB admite unas 1.000 escrituras por segundo en cada una; si el índice se satura, frena también las escrituras de la tabla. A la escala del proyecto no se llega. Si hiciera falta, se repartiría la clave (`PENDING#0`…`PENDING#9`) y `expire-due` consultaría cada parte.
- **Sin límite de reservas por usuario (pendiente de hablar con el equipo):** una persona puede reservar varios vehículos a la vez, y un script con un solo token podría tener reservada toda la flota, renovándola al cancelar y volver a reservar, y llenar la analítica de `ReservationRejected`. Propuesta: un cerrojo por usuario (`USERLOCK#<user_ref>`) en la misma transacción que el del vehículo, igual que `LOCK#`, que limite las reservas activas por persona.
- `GET /availability/vehicles/{id}` no exige autenticación. Es de Disponibilidad (B).
