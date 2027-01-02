# Mantenimiento

Órdenes de mantenimiento. Una orden se abre para un vehículo con batería baja, avería o uso anómalo, y lleva **una tarea**: recarga, reparación o revisión. **Solo puede haber una orden abierta por vehículo**: si se pide otra, se abre al acabar la primera.

Ciclo de la orden (entre paréntesis, el estado del vehículo en Disponibilidad, plan §4):

```
CREATED --withdraw--> WITHDRAWN (WITHDRAWN) --start-task--> IN_PROGRESS (CHARGING con RECHARGE, REPAIRING con REPAIR o REVIEW)
        --complete--> COMPLETED (READY_FOR_SERVICE) --return-to-service--> RETURNED (AVAILABLE)

IN_PROGRESS --switch-to-repair--> REPLACED, y se abre otra orden en IN_PROGRESS con REPAIR (REPAIRING)
IN_PROGRESS --complete, con algo pendiente--> REPLACED, y se abre otra orden en IN_PROGRESS con la tarea pendiente
```

Cada acción solo vale desde el estado anterior; si no, responde 409 `invalid_order_status`. Para recargar y además revisar, se piden las dos órdenes.

Si la verificación de una recarga o una revisión falla, `switch-to-repair` cierra esa orden (`REPLACED`) y abre otra por avería (`BREAKDOWN`), con la reparación ya empezada. Las dos se guardan a la vez y quedan enlazadas con `next_order_id` y `previous_order_id`. El vehículo no vuelve al servicio entre una y otra. Este endpoint no estaba en el plan.

**Pedir otra orden con una abierta.** Se usa el mismo `POST /maintenance/orders`. Lo que se pide queda anotado en la orden abierta (`notices`) y se atiende después, cada cosa en su orden. Van por urgencia: avería, batería baja y revisión.

- **Al terminar la tarea:** `complete` con `OK` cierra la orden (`REPLACED`, con la tarea `COMPLETED`) y abre la siguiente, ya empezada. Con `FAILED`, lo pendiente espera.
- **Con `switch-to-repair`:** la avería anotada se da por atendida y lo demás pasa a la orden nueva.
- **Si se pide con la orden ya en `COMPLETED`:** la orden siguiente se abre en `CREATED` al hacer `return-to-service`. El vehículo vuelve a estar disponible hasta que alguien lo retire.

## API

Documentación interactiva en `/docs` con el servicio arrancado. Todo, salvo `/health`, necesita un token de acceso de Identidad con rol `maintenance` o `admin`. `POST /maintenance/orders` admite también el token de servicio de L2 en la cabecera `X-Service-Token`; en lo que pide L2, `created_by` y el `user_ref` de los eventos son `maintenance-detector`.

| Endpoint | Para qué |
| :--- | :--- |
| `POST /maintenance/orders` | Abrir una orden, o dejarla pendiente si el vehículo ya tiene una |
| `GET /maintenance/orders` | Listar, de la más reciente a la más antigua. Filtros: `status`, `vehicle_id` |
| `GET /maintenance/orders/{order_id}` | Consultar una orden |
| `POST /maintenance/orders/{order_id}/withdraw` | Retirar el vehículo |
| `POST /maintenance/orders/{order_id}/start-task` | Crear y empezar la tarea |
| `POST /maintenance/orders/{order_id}/complete` | Terminar la tarea |
| `POST /maintenance/orders/{order_id}/return-to-service` | Devolver el vehículo y cerrar la orden |
| `POST /maintenance/orders/{order_id}/switch-to-repair` | Cerrar la orden y abrir otra de reparación |
| `GET /health` | Comprobar que el servicio responde |

- **Orden:** `vehicle_id` (UUID), `vehicle_type` (`bike`, `scooter`), `zone_id` (UUID), `reason` (`LOW_BATTERY`, `BREAKDOWN`, `REVIEW_DUE`) y, si se quiere, `description` y `detected_at` (cuándo se detectó, con zona horaria; por defecto, ahora).
- **Respuesta al pedir una orden:**
  - **201:** se ha abierto. Devuelve la orden nueva.
  - **200:** el vehículo ya tenía una abierta y lo pedido queda pendiente en su `notices`. Devuelve la orden abierta, cuyo `reason` no es el que se ha pedido. De lo que se manda se guardan `reason`, `description` y `detected_at`; el tipo y la zona son los de la orden abierta.
  - **409 `order_already_open`:** no cambia nada, porque ese motivo ya es el de la orden abierta o ya está en `notices`. Quien reintente de forma automática debe darlo por hecho.
- **`detected_at`:** con la orden abierta en `COMPLETED`, su mismo motivo queda pendiente si se detectó después de terminar la tarea. Quien reintente de forma automática debe mandarlo siempre: sin él, cuenta como detectado ahora y pediría otra tarea igual. No se compara con las órdenes anteriores del vehículo: un aviso de batería que llegue con mucho retraso, ya en la reparación siguiente, abre otra recarga.
- **`start-task`:** la tarea la decide el motivo de la orden: `LOW_BATTERY` → `RECHARGE`, `BREAKDOWN` → `REPAIR`, `REVIEW_DUE` → `REVIEW`. Cuerpo opcional: `description`.
- **`complete`:** `task_id` (el de `task` en la orden), `result` (`OK` o `FAILED`) y, si se quiere, `notes`. Con `FAILED` la orden sigue en `IN_PROGRESS` y no se emite ningún evento.
- **`switch-to-repair`:** solo si la última verificación dio `FAILED` y la tarea no es ya una reparación. Cuerpo opcional: `description`; sin él, la orden nueva hereda las notas de la verificación. Responde 201 con la **orden nueva**: las acciones siguientes van con su `order_id`. Si se pierde la respuesta, está en el `next_order_id` de la primera.
- **`return-to-service`:** cuerpo opcional: `zone_id` (UUID), la zona donde se deja el vehículo. Sustituye a la de la orden y sale en `VehicleReturnedToService`. Sin él, vuelve a la zona de la orden.
- `withdraw` no lleva cuerpo.

- **Respuesta:** todas devuelven la orden. Su tarea va en `task`, que es `null` hasta `start-task`.
- **Páginas:** `limit` (50 por defecto, 100 como máximo). Si `next_cursor` no es null, se pide la página siguiente con `?cursor=<next_cursor>`.
- Con `BACKEND=aws`, una orden recién creada puede tardar un instante en salir en el listado. La consulta por `order_id` es inmediata.

### Errores

Todos tienen la forma `{"detail": ..., "code": ...}`. Los clientes deben decidir con `code`, no con el texto.

| Estado | `code` | Qué hacer |
| :--- | :--- | :--- |
| 401 | `invalid_token` | Renovar el token o volver a iniciar sesión |
| 401 | `invalid_service_token` | Solo en `POST /maintenance/orders`: L2 y Mantenimiento no tienen la misma `DETECTOR_TOKEN_KEY` |
| 403 | `forbidden` | Hace falta el rol `maintenance` o `admin` |
| 404 | `order_not_found` | La orden no existe |
| 404 | `vehicle_not_found` | Disponibilidad no conoce el vehículo |
| 409 | `vehicle_not_withdrawable` | El vehículo no está en `AVAILABLE` ni en `LOW_BATTERY`: esperar a que quede libre |
| 409 | `task_changed` | `task_id` no es la tarea de la orden: volver a consultarla |
| 409 | `repair_not_allowed` | Ya es una reparación, o falta una verificación con `FAILED` |
| 409 | `order_already_open` | El vehículo ya tiene una orden abierta o pendiente por ese motivo: está en la que indica `order_id` |
| 409 | `invalid_order_status` | La orden no está en el estado que necesita la acción. Si está en `REPLACED`, seguir con la de `next_order_id` |
| 409 | `concurrent_update` | Repetir la petición: no se ha aplicado nada |
| 408, 413 | `request_timeout`, `body_too_large` | La petición tardó más de 10 segundos en llegar o supera 16 KB |
| 422 | `invalid_request` | Corregir los datos |
| 500 | `internal_error` | Fallo del servicio: buscar el `X-Correlation-ID` en los logs |
| 503 | `availability_unavailable` | No se pudo consultar Disponibilidad. No se ha aplicado nada: repetir más tarde |

## Eventos

| Evento | Sentido | `data` |
| :--- | :--- | :--- |
| `MaintenanceOrderCreated` | Emite | `order_id`, `user_ref`, `vehicle_id`, `vehicle_type`, `zone_id`, `reason` |
| `VehicleWithdrawnForMaintenance` | Emite | `order_id`, `user_ref`, `vehicle_id`, `vehicle_type`, `zone_id` |
| `MaintenanceTaskStarted` | Emite | Los mismos, más `task_id` y `task_type` |
| `MaintenanceCompleted` | Emite | Los mismos, más `task_id`, `reason` y `task_type` |
| `VehicleReturnedToService` | Emite | `order_id`, `user_ref`, `vehicle_id`, `vehicle_type`, `zone_id` |

Si la orden sustituye a otra, `MaintenanceOrderCreated` y `MaintenanceCompleted` llevan además `previous_order_id` y `previous_reason`, el motivo de la primera. Al sustituir una orden se emiten `MaintenanceOrderCreated` y `MaintenanceTaskStarted` de la nueva; el primero indica también que la anterior se ha cerrado. No se emite `MaintenanceCompleted` de la anterior, porque el vehículo pasaría a `READY_FOR_SERVICE` y desde ahí no admite otra tarea.

Si `return-to-service` abre otra orden, emite `VehicleReturnedToService` y `MaintenanceOrderCreated`, este sin los datos de la anterior: ya emitió su propio `MaintenanceCompleted`. Anotar un aviso no emite nada.

Cada cambio de la orden y su evento se guardan en la misma transacción (outbox). Las descripciones no van en los eventos: son texto libre y el lake es inmutable.

Disponibilidad decide si el cambio del vehículo es legal: Al retirar, Mantenimiento consulta a Disponibilidad y solo sigue si el vehículo está en `AVAILABLE` o `LOW_BATTERY`. Si cambia de estado justo después de la consulta, Disponibilidad rechaza el evento y va a la DLQ (plan §4).

## Tabla DynamoDB (para el Terraform)

Nombre: `<RESOURCE_PREFIX>maintenance`, p. ej. `um-texe-maintenance`. Todas las claves son de tipo texto.

| | HASH | RANGE | Proyección |
| :--- | :--- | :--- | :--- |
| Tabla | `PK` | `SK` | |
| Índice global `orders-by-date` | `entity` | `list_key` | `ALL` |
| Índice global `orders-by-vehicle` | `vehicle_id` | `list_key` | `ALL` |

Además necesita Streams con `NEW_IMAGE` y TTL sobre `ttl`, como todas las que usan el outbox (ver [how_to_use](../../docs/how_to_use.md)).

## Configuración

| Variable | Obligatoria | Valor por defecto |
| :--- | :--- | :--- |
| `BACKEND` | Sí | — (`memory` o `aws`) |
| `AVAILABILITY_URL` | Sí (con `BACKEND` en `aws`) | — Link a la API de disponibilidad para consultar estado de recursos |
| `JWT_SIGNING_KEY` | Sí | — La misma que Identidad. Mínimo 32 bytes |
| `DETECTOR_TOKEN_KEY` | Sí | — La misma que L2, y propia de esta pareja: Mantenimiento no arranca si coincide con `JWT_SIGNING_KEY`. Mínimo 32 bytes |
| `HOST`, `PORT` | No | `127.0.0.1`, `8000`. En un contenedor, `HOST=0.0.0.0` |

Con `BACKEND=aws` no arranca si una de las dos claves es la de `.env.example`, que es pública.

Las comunes (`RESOURCE_PREFIX`, `AWS_REGION`, `LOG_LEVEL`...) están en `shared/urbanmove_shared/config.py`.

## Arrancar y probar

Desde la raíz del repo, en PowerShell:

```powershell
pip install -e "shared[test]" httpx -r services/maintenance/requirements.txt
$env:BACKEND = "memory"; $env:PORT = "8002"; $env:JWT_SIGNING_KEY = "clave-solo-para-desarrollo-local-123"
$env:DETECTOR_TOKEN_KEY = "detector-local-para-pruebas-12345"
python -m services.maintenance.main
```

Tests, sin AWS (DynamoDB se simula con `moto`):

```powershell
python -m pytest services/maintenance
```

## Pendiente

- **`BACKEND=aws`:** el repositorio de DynamoDB funciona contra `moto`, pero aún no se ha probado en AWS.
