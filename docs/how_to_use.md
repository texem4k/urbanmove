# How to Use...

Sería un README con las operaciones y cosas que vayamos añadiendo para saber cómo funciona. Por que son muchos servicios y cosas, y estaría bien tener un lugar donde añadir cómo funcionan
ciertos módulos o componentes de la app.



### Outbox y relay
#### Qué garantiza
- **No se pierde ningún evento.** El cambio de la entidad y el evento se escriben en la misma transacción de DynamoDB (`transact_with_event`). Si la transacción falla, no hay cambio ni evento. Si SNS falla después, el evento sigue en la tabla y DynamoDB Streams reintenta.
- **At-least-once.** Un evento puede publicarse más de una vez (reintento de Streams, caída entre publicar y confirmar). Los consumidores deduplican por `event_id` con `ProcessedEvents` / `process_once`.
- **Sin garantía de orden.** Cada ítem de outbox tiene su propia clave, así que Streams no ordena eventos de una misma entidad, y SNS estándar tampoco. Dos eventos de la misma reserva pueden llegar al revés.

#### Cómo usarlo en un servicio
```python
transact_with_event(tabla, [
    Put({"PK": "RES#r1", "SK": "META", "status": "PENDING"}),
    Put({"PK": "LOCK#v1", "SK": "LOCK"}, if_not_exists=True),
], "domain", new_event("ReservationCreated", "reservations", {...}), ahora)
```
Operaciones disponibles: `Put`, `Update` (con `expect` para validar el estado actual), `Delete` y `ConditionCheck`. Máximo 100 operaciones y un ítem no puede aparecer dos veces.

- **Obtener la tabla:** `build_transactional_table(settings, nombre_tabla)` de `shared/urbanmove_shared/adapters/factory.py`. Con `BACKEND=memory` devuelve una `InMemoryTransactionalTable` por nombre que publica su outbox en el bus de la factory (lo que en AWS hacen Streams + `outbox-relay`); con `BACKEND=aws`, `DynamoTransactionalTable`. En tests se puede crear `InMemoryTransactionalTable()` directamente; con `publisher=` publica el outbox al confirmar, sin él los eventos solo quedan en la tabla.
- **Leer:** `tabla.get(pk, sk)` devuelve el ítem o `None`. Es una lectura consistente (ve siempre la última escritura) y devuelve una copia con valores `str`/`int`, nunca `Decimal`.
- **Consultar:** `tabla.query((atributo, valor), atributo_orden, index=..., up_to=..., limit=..., descending=...)` devuelve los ítems con ese valor, ordenados. Sin `index`, sobre la tabla base (`("PK", valor)` y `"SK"`), con lectura consistente. Con `index`, sobre ese índice global, que DynamoDB actualiza unos instantes después de cada escritura: si vas a cambiar algo de lo leído, vuelve a leerlo con `get`. En memoria recorre los ítems, así que funciona igual sin crear índices. Ejemplo: `services/reservations/adapters/table_repository.py`.
- **Solo `str` e `int`.** Ni `None`, ni `bool`, ni `float`, ni listas o dicts: guarda fechas en ISO 8601 y estructuras como texto JSON. La tabla en memoria rechaza otros tipos con `ValueError`: DynamoDB los guardaría con otro tipo (`bool`, `NULL`, números como `Decimal`) y lo leído ya no sería igual a lo escrito.

#### Reglas para los consumidores (orden)
- No asumas que `ReservationCreated` llega antes que `ReservationConfirmed`.
- Decide con el `timestamp` del envelope o con la tabla de estados cerrados (plan §4): una transición imposible desde el estado actual se descarta o se aparca.
- Aplica el cambio de forma idempotente y deduplica por `event_id`.
Pendiente (no implementado): clave por entidad si alguna app necesita orden estricto.

#### Qué eventos no pasan por el outbox
Los de `interactions` (`AvailabilitySearched`, `VehicleTelemetryReceived`, `ReservationRejected`...) no cambian estado: se publican directo en SNS. `ReservationRejected` nace de una transacción que falló, así que no puede ir dentro de ella.

#### Datos para el Terraform (pendiente)
- Tabla de cada servicio: `PK`/`SK` de tipo texto, Streams con `NEW_IMAGE`, TTL sobre el atributo `ttl`.
- Event source mapping hacia la Lambda `outbox-relay`: `ReportBatchItemFailures`, filtro `eventName = INSERT`, destino de error en SQS (DLQ), `MaximumRetryAttempts` acotado. Streams descarta registros a las 24 h y el destino de error guarda solo la posición del registro, no su contenido; el ítem sigue en la tabla 7 días.
- Variables de la Lambda: `BACKEND=aws`, `SNS_TOPIC_ARN_DOMAIN`, `SNS_TOPIC_ARN_INTERACTIONS`, `SNS_TOPIC_ARN_PLATFORM`.
- Permisos: `sns:Publish` en los tres tópicos y lectura del stream.
- Métricas: `OutboxPublished`, `OutboxPublishFailed`, `OutboxPoisoned` (ítem corrupto omitido).

### Deduplicar eventos con `process_once`
`process_once(processed, evento, funcion)` ejecuta la función una sola vez por `event_id`. `processed` sale de `build_processed_events(settings, nombre_tabla, lease_segundos)`.
- **Devuelve `False`** si el evento ya estaba hecho: se puede confirmar.
- **Lanza `EventInProgress`** si está a medias en otro proceso: no hay que confirmarlo. Si ese proceso ha muerto, la cola lo volverá a entregar.
- **`lease_segundos`** debe ser mayor que lo que tarda en procesarse un lote y menor que el visibility timeout de la cola.
- **Una tabla por consumidor.** Solo se mira el `event_id`: si dos servicios compartieran tabla, el primero en procesar un evento haría que el otro se lo saltara.
- **La función debe poder repetirse sin daño.** Si el proceso muere después de hacer el trabajo y antes de marcar el evento como hecho, se ejecutará otra vez.

### Lambda `maintenance-detector` (L2)
Lee avisos de SQS y pide la orden a Mantenimiento con `POST /maintenance/orders`. Si el vehículo ya tiene una abierta, Mantenimiento responde 200 y atiende el aviso al acabarla. Si el aviso no aporta nada nuevo, responde 409 `order_already_open` y L2 lo da por atendido.

| Evento | Qué hace |
| :--- | :--- |
| `VehicleBatteryLow` | Orden `LOW_BATTERY` |
| `VehicleUsageThresholdReached` | Orden `REVIEW_DUE` |
| `IncidentReported` con `BREAKDOWN`, `VANDALISM` o `BLOCKED` | Orden `BREAKDOWN` |
| `IncidentReported` con `MISSING` | Solo log y métrica: no hay vehículo que reparar |
| Cualquier otro | Lo confirma sin hacer nada |

- **Datos que necesita:** `vehicle_id` (UUID), `vehicle_type` (`bike` o `scooter`) y `zone_id` (UUID); las incidencias, además, `incident_id` e `incident_type`.
- **Urgencia:** atiende cada lote en el orden avería, batería baja y revisión.
- **Fallos:** solo vuelven a la cola los mensajes que fallan; los que no se pueden arreglar acaban en la DLQ. Si Mantenimiento no responde, vuelve todo lo pendiente del lote.
- **Métricas:** `MaintenanceOrderOpened`, `MaintenanceNoticeRecorded`, `MissingVehicleReported`, `MaintenanceDetectionFailed`. `MaintenanceNoticeRecorded` cuenta los avisos que quedan pendientes en una orden ya abierta. Los repetidos no cuentan en ninguna: solo se ven en el log.

#### Configuración

| Variable | Obligatoria | Valor |
| :--- | :--- | :--- |
| `BACKEND` | Sí | `aws` en la Lambda |
| `ENVIRONMENT` | Con `aws` | Es una dimensión de las métricas (p. ej. `dev`) |
| `RESOURCE_PREFIX` | No, pero hace falta en AWS | El de la cuenta, p. ej. `um-texe-`: de él sale el nombre de la tabla |
| `MAINTENANCE_URL` | Sí | `http(s)://host[:puerto]` de Mantenimiento, **sin ruta**: L2 añade `/maintenance/orders` |
| `DETECTOR_TOKEN_KEY` | Sí | La misma que Mantenimiento y distinta de cualquier otra clave. Al menos 32 bytes; en AWS se rechaza la de `.env.example` |

No definir `SERVICE_NAME`: cambiaría la dimensión `service` de las métricas.

**Token:** L2 se identifica con la cabecera `X-Service-Token`, un token de 60 s que firma en cada llamada (`ServiceTokenSigner`, emisor `ISSUER_MAINTENANCE_DETECTOR`). Solo vale para `POST /maintenance/orders`. Si las claves no coinciden, Mantenimiento responde 401 y los avisos vuelven a la cola.

#### Datos para el Terraform
`<p>` es `RESOURCE_PREFIX`.
- **Función:** `<p>maintenance-detector`, runtime `python3.12`, handler `handler.lambda_handler`, timeout de 40 s. Además de la biblioteca estándar y `boto3`, el zip lleva `PyJWT`.
- **Cola:** `<p>maintenance-detector`, suscrita al tópico `domain` con un filtro para esos tres eventos, y su DLQ `<p>maintenance-detector-dlq`. Visibility timeout de 240 s.
- **Reintentos:** `maxReceiveCount = 5`. Si Mantenimiento está caído más de unos 20 minutos (5 × 240 s), los avisos acaban en la DLQ y hay que reprocesarlos.
- **Event source mapping:** con `ReportBatchItemFailures` y lotes de 5 mensajes. Cada aviso hace una llamada con un límite de 3 s. El alquiler de `process_once` es de 60 s, entre los 40 s de la Lambda y los 240 s de la cola.
- **Tabla de eventos procesados:** `<p>maintenance-detector`, con `PK`/`SK` de tipo texto y TTL sobre `ttl`. Sin Streams.
- **Clave:** `DETECTOR_TOKEN_KEY` en un parámetro `SecureString` de SSM. Llega como variable de entorno a L2 y a Mantenimiento, y a nadie más. Hay que cambiarla en los dos a la vez.
- **Permisos:** leer y borrar mensajes de la cola, y `dynamodb:GetItem`, `PutItem`, `UpdateItem` y `DeleteItem` sobre la tabla. En Academy los da `LabRole`.
- **Ejecuciones a la vez (propuesta, por acordar):** el plan (§6) pide concurrencia reservada en todas las Lambdas. Para L2 se propone `maximum_concurrency = 2` (el mínimo) en el `scaling_config` del event source mapping. Protege igual a Mantenimiento, no quita capacidad al resto de la cuenta y no gasta intentos: con una reserva baja, los mensajes que no caben pueden acabar en la DLQ sin haberse procesado.
- **Alarmas:**
  - **DLQ con mensajes:** `ApproximateNumberOfMessagesVisible` de `<p>maintenance-detector-dlq`, 1 o más. Es la más importante: son avisos sin orden, que hay que reprocesar a mano.
  - **Cola atascada:** `ApproximateAgeOfOldestMessage` de `<p>maintenance-detector`, más de 300 s. Salta tras el primer intento fallido, mucho antes de que los avisos lleguen a la DLQ (unos 20 minutos). No subirla de 480 s: SQS deja de contar en esta métrica los mensajes recibidos tres veces, y con reintentos cada 240 s no saltaría.
  - **Errores de la función:** `Errors`, 1 o más. Solo cuenta si falla la ejecución entera, p. ej. por mala configuración o por pasarse de tiempo. Los avisos que L2 devuelve a la cola no cuentan ahí, sino en la métrica `MaintenanceDetectionFailed`.
- **HTTPS:** L2 va sin VPC (plan §1), así que llama a Mantenimiento por el balanceador público. Sin HTTPS el token viaja en claro: durante 60 s, quien lo capture puede pedir órdenes y, al pedirlas para un vehículo que ya tiene una abierta, ver los datos de esa orden. No puede retirar vehículos, pero un aviso falso en una orden abierta alarga el mantenimiento: al completarla empieza otra tarea. Si hay certificado, usar `https://` en `MAINTENANCE_URL`.

### Autenticación y middleware de los servicios
Cada servicio valida el token de Identidad en local con las piezas de `shared`; no hay que copiarlas. Requieren `pip install -e "shared[web]"`.
```python
tokens = JwtTokenVerifier(clave, clock)        # urbanmove_shared.adapters.jwt_verifier
actor = tokens.verify_access(token)            # Actor(user_ref, role, auth_time, access_token) o InvalidToken -> 401
app.add_middleware(BodyLimit)                  # urbanmove_shared.middleware
app.add_middleware(CorrelationId)              # el último añadido es el más externo
```
- Qué puede hacer cada rol lo decide cada servicio, no `shared`.
- `CorrelationId` llama a `set_correlation_id` al empezar cada petición. Desde ahí, los logs y `new_event` usan ese id sin pasárselo.
- Ejemplo completo: `services/maintenance/api.py`.

### Consumir eventos en un servicio
Cada servicio escribe solo `handle(envelope)`, que traduce el evento a su dominio. El bucle común está en `shared/urbanmove_shared/consumer_loop.py`:
```python
consumer = build_consumer(settings, "identity")    # cola <RESOURCE_PREFIX>identity; en memoria, el bus de la factory
worker = ConsumerWorker(consumer, lambda e: handle(e, service))
worker.start()   # al arrancar la app (lifespan de FastAPI)
worker.stop()    # al pararla
```
- Un evento que falla no se confirma: SQS lo reintenta y, si sigue fallando, acaba en la DLQ. Los demás del lote siguen.
- La entrega es at-least-once: `handle` debe dar el mismo resultado si un evento llega dos veces, o usar `process_once`.
- `stop` espera como mucho 8 s, aunque una lectura larga de SQS dure hasta 20: lo leído y no confirmado vuelve a la cola, así que no se pierde.
- Ejemplo completo: `services/identity/main.py`.
