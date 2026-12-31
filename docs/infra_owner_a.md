# Infraestructura de Identidad, Perfiles y Reservas (para B)

Lo que necesitan `services/identity`, `services/profiles` y `services/reservations` para desplegarse en AWS. El código ya funciona con `BACKEND=aws`, probado contra `moto`. Falta el Terraform y el workflow de despliegue, que son de B. `<p>` es `RESOURCE_PREFIX` (p. ej. `um-texe-`).

Si algo de aquí no encaja con cómo está montado el resto, se cambia: avisad a A.

## Resumen

| Recurso | Identidad | Perfiles | Reservas |
| :--- | :--- | :--- | :--- |
| Tabla DynamoDB | `<p>identity` | `<p>profiles` | `<p>reservations`, **con dos índices** |
| Cola SQS (y su DLQ) | `<p>identity` (`<p>identity-dlq`) | `<p>profiles` (`<p>profiles-dlq`) | `<p>reservations` (`<p>reservations-dlq`) |
| Suscripción al tema `domain` | `UserProfileUpdated`, `UserDeactivated` | `UserRegistered` | `RideStarted` |
| Secretos (SSM) | `JWT_SIGNING_KEY`, `PSEUDONYM_KEY`, `SERVICE_TOKEN_KEY` | `JWT_SIGNING_KEY`, `SERVICE_TOKEN_KEY` | `JWT_SIGNING_KEY`, `EXPIRATION_TOKEN_KEY` |
| Imagen | `services/identity/Dockerfile` | `services/profiles/Dockerfile` | `services/reservations/Dockerfile` |
| Puerto, salud | 8000, `GET /health` | 8000, `GET /health` | 8000, `GET /health` |

Los nombres de tabla y cola los calcula el código a partir de `RESOURCE_PREFIX` (como Mantenimiento): no hay `TABLE_NAME` ni URL de cola que pasar.

## Tablas

Las tres son como el resto (`docs/how_to_use.md`):

- `PK` (hash) y `SK` (range), de tipo `S`.
- `billing_mode = "PAY_PER_REQUEST"`.
- Streams con `NEW_IMAGE`, conectado a la Lambda `outbox-relay` con el filtro de `docs/how_to_use.md` (`eventName = INSERT`). Además conviene filtrar `PK` que empiece por `OUTBOX#`: estas tablas tienen muchas escrituras que no son eventos (cada login escribe su contador de intentos), y así la Lambda no se despierta para nada.
- TTL sobre el atributo `ttl`. Solo lo llevan los elementos `OUTBOX#`: **nada más caduca ni se borra**.
- Recomendado: `point_in_time_recovery` y `deletion_protection_enabled`. Son los únicos datos de usuarios de la plataforma, y la `PSEUDONYM_KEY` no permite reconstruirlos.
- Identidad y Perfiles, sin índices secundarios. **Reservas necesita dos índices globales**, los dos con proyección `ALL` y claves de tipo `S`:

| Índice | Hash | Range | Para qué |
| :--- | :--- | :--- | :--- |
| `reservations-by-user` | `user_ref` | `created_at` | «Mis reservas» |
| `reservations-by-status` | `status` | `expires_at` | Encontrar las reservas vencidas |

Solo las reservas tienen esos atributos, así que los índices no contienen nada más. Los nombres están en `services/reservations/adapters/table_repository.py`.

Filtro del event source mapping, en Terraform:

```hcl
filter_criteria {
  filter {
    pattern = jsonencode({
      eventName = ["INSERT"]
      dynamodb  = { NewImage = { PK = { S = [{ prefix = "OUTBOX#" }] } } }
    })
  }
}
```

## Colas y suscripciones

Una cola estándar por servicio, suscrita al tema SNS `domain` con una **política de filtro sobre el cuerpo del mensaje** (`filter_policy_scope = "MessageBody"`). El cuerpo es el sobre del evento, que lleva `event_type` y `source` en el primer nivel. Los atributos del mensaje no sirven para esto: el publicador de `shared` solo pone `event_type`.

```hcl
# Identidad: solo eventos de Perfiles
filter_policy_scope = "MessageBody"
filter_policy       = jsonencode({ event_type = ["UserProfileUpdated", "UserDeactivated"], source = ["profiles"] })
# Perfiles: solo eventos de Identidad
filter_policy_scope = "MessageBody"
filter_policy       = jsonencode({ event_type = ["UserRegistered"], source = ["identity"] })
# Reservas: solo eventos de Viajes
filter_policy_scope = "MessageBody"
filter_policy       = jsonencode({ event_type = ["RideStarted"], source = ["rides"] })
```

El código también comprueba `source` y descarta, con un aviso en el log, lo que venga de otro servicio. El filtro evita que esos mensajes lleguen a la cola.

- **Entrega:** `raw_message_delivery` puede ser `true` o `false`: el consumidor de `shared` entiende los dos formatos.
- **Política de la cola:** debe permitir `sqs:SendMessage` al tema `domain` (condición `aws:SourceArn`).
- **Tiempos:**
  - `receive_wait_time_seconds = 20`: el consumidor ya hace lecturas largas de 20 s.
  - `visibility_timeout_seconds = 60`: cada evento se procesa en milisegundos, y 60 s dejan margen.
- **DLQ** con `maxReceiveCount = 5` y retención de 14 días. Un evento que falla 5 veces es un error del código o un evento mal formado: se revisa a mano (`tools/dlq_reprocess/`).
- **Sin deduplicación:** todo lo que hacen estos consumidores es idempotente, así que no necesitan `ProcessedEvents`.

## Secretos

El código solo lee variables de entorno. En AWS llegan así:

1. **GitHub Secrets** del repositorio: `JWT_SIGNING_KEY`, `PSEUDONYM_KEY`, `SERVICE_TOKEN_KEY` y `EXPIRATION_TOKEN_KEY`.
2. **Workflow de despliegue:** los pasa a Terraform como variables de entorno `TF_VAR_jwt_signing_key`, `TF_VAR_pseudonym_key`, `TF_VAR_service_token_key` y `TF_VAR_expiration_token_key`.
3. **Terraform:** variables con `sensitive = true`, que guarda en `aws_ssm_parameter` de tipo `SecureString`.
4. **ECS:** la definición de la tarea los inyecta con `secrets = [{ name = "JWT_SIGNING_KEY", valueFrom = <ARN del parámetro> }]`. El rol de ejecución necesita `ssm:GetParameters` sobre ellos.

| Secreto | Lo usan | Formato | OJO |
| :--- | :--- | :--- | :--- |
| `JWT_SIGNING_KEY` | Identidad, Perfiles y todo servicio que valide tokens | Al menos 32 bytes | La misma en todos. Cambiarla cierra todas las sesiones, pero no pierde datos |
| `SERVICE_TOKEN_KEY` | **Solo** Identidad y Perfiles | Al menos 32 bytes, distinta de `JWT_SIGNING_KEY` | Con ella Perfiles se identifica al reservar correos. No se la deis a ningún otro servicio: quien la tenga puede pedir reservas en nombre de Perfiles. Cambiarla no pierde datos, pero hay que cambiarla en los dos a la vez |
| `EXPIRATION_TOKEN_KEY` | **Solo** Reservas y la Lambda L1 (`reservation-expiration`) | Al menos 32 bytes, distinta de `JWT_SIGNING_KEY` y de `SERVICE_TOKEN_KEY` | Con ella L1 se identifica al llamar a `POST /reservations/expire-due`. En la Lambda llega como variable de entorno, desde el mismo parámetro SSM. Hay que cambiarla en los dos a la vez |
| `PSEUDONYM_KEY` | Solo Identidad | Al menos 32 bytes | **No se puede cambiar nunca** cuando ya hay cuentas: con otra clave nadie podría entrar y los `user_ref` dejarían de corresponder a sus usuarios. Si se pierde, igual. Guardad una copia fuera de AWS |

Para generarlos: `python -c "import secrets; print(secrets.token_urlsafe(48))"`.

Con `BACKEND=aws`, el servicio no arranca si falta un secreto, si es corto o si es el valor público de `.env.example`.

**Cuidado con el estado de Terraform:** guarda el valor de los parámetros SSM en claro. El backend del estado tiene que estar cifrado y con acceso restringido.

## Variables de entorno de las tareas

| Variable | Identidad | Perfiles | Reservas |
| :--- | :--- | :--- | :--- |
| `BACKEND` | `aws` | `aws` | `aws` |
| `AWS_REGION`, `RESOURCE_PREFIX`, `ENVIRONMENT`, `LOG_LEVEL` | Las comunes | Las comunes | Las comunes |
| `IDENTITY_URL` | — | URL interna de Identidad (p. ej. la del balanceador). Perfiles la llama para reservar correos | — |
| `AVAILABILITY_URL` | — | — | URL interna de Disponibilidad. Reservas la llama en cada reserva (`GET /availability/vehicles/{id}`) |
| `ACCESS_TOKEN_TTL_SECONDS`, `REFRESH_TOKEN_TTL_SECONDS` | Opcionales (900 y 604800) | — | — |
| `RESERVATION_TTL_SECONDS` | — | — | Opcional (60) |
| `SNS_TOPIC_ARN_DOMAIN`, `SNS_TOPIC_ARN_INTERACTIONS`, `SNS_TOPIC_ARN_PLATFORM` | — | — | Los ARN de los tres temas. Reservas publica `ReservationRejected` directamente en `interactions`; el cliente SNS de `shared` pide los tres |

`HOST` y `PORT` ya vienen en la imagen (`0.0.0.0`, `8000`).

## Permisos del rol de la tarea

En AWS Academy se usa `LabRole`, que ya los tiene. Fuera de Academy, el rol de la tarea necesita:

- **DynamoDB, sobre su tabla:** `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem` y `dynamodb:ConditionCheckItem`. Todas las escrituras van en `TransactWriteItems`, pero IAM no tiene una acción con ese nombre: comprueba por separado cada operación de dentro de la transacción. Reservas necesita además `dynamodb:Query` sobre sus índices (`<ARN de la tabla>/index/*`).
- **SQS, sobre su cola:** `sqs:GetQueueUrl`, `sqs:ReceiveMessage` y `sqs:DeleteMessage`.
- **SNS:** Identidad y Perfiles no publican nada directamente: sus eventos salen por el outbox y `outbox-relay`. Reservas igual, salvo `ReservationRejected` (alto volumen, solo para el lake), que publica directamente: necesita `sns:Publish` sobre el tema `interactions`.

## ECS y balanceador

- **Imágenes:** se construyen desde la raíz del repo, en formato docker (`docker build -f services/<svc>/Dockerfile .`). Se suben a ECR. Corren sin root (uid 10001).
- **Comprobación de salud:** ECS no lee el `HEALTHCHECK` del Dockerfile, así que hay que ponerlo en la definición de la tarea: `["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"]`. El *target group* también usa `/health`. `/health` responde **503** si el consumidor de eventos murió o lleva unos 25 s sin poder leer la cola: así ECS reemplaza la tarea en vez de dejarla atendiendo peticiones sin procesar eventos.
- **Tamaño:**
  - **Identidad:** cada login calcula Argon2id (~100 ms de una CPU y 7 MiB). Con 40 a la vez, unos 300 MiB en total: **512 MB** de memoria bastan. La CPU es lo que limita: con 0,25 vCPU caben unos 2 logins por segundo. Si hace falta más, mejor más copias que tareas más grandes (Fargate exige al menos 1 GB con 0,5 vCPU). Escalar por CPU.
  - **Perfiles y Reservas:** basta con 0,25 vCPU y 512 MB.
- **`initProcessEnabled = true`** en `linuxParameters` del contenedor: el proceso de Python es el PID 1 y, mientras arranca (unos 3 s), ignora SIGTERM. Con un init delante, una parada durante el arranque no espera los 30 s.
- **Parada:** el servicio termina en menos de 30 s: hasta 20 para cerrar las conexiones y hasta 8 para parar el consumidor. Basta con el `stopTimeout` por defecto (30 s); no hay que bajarlo.
- **Balanceador:** `idle_timeout` de 60 s (el de AWS por defecto). El servicio mantiene las conexiones 75 s, más que el balanceador, a propósito.
- **Red:** Reservas tiene que poder llamar a Disponibilidad (`AVAILABILITY_URL`), y L1 a `POST /reservations/expire-due`. Ese endpoint no necesita token de usuario, pero sí el de servicio de L1: puede ir por el mismo balanceador.

## Lambda L1 (`reservation-expiration`)

Lo que necesita para llamar a Reservas:
- **Programación:** EventBridge, cada minuto (`rate(1 minute)`).
- **Llamada:** `POST <URL de Reservas>/reservations/expire-due`, sin cuerpo, con la cabecera `X-Service-Token`. Responde `{"expired": n}`; caduca como mucho 500 por llamada y el resto en la siguiente.
- **Token:** lo firma `ServiceTokenSigner` de `shared/urbanmove_shared/service_token.py`, con `EXPIRATION_TOKEN_KEY` y el emisor `urbanmove-reservation-expiration`. Dura 60 s: se firma uno por llamada.
- **Variables:** `EXPIRATION_TOKEN_KEY` (del mismo parámetro SSM que Reservas) y la URL de Reservas.
- **Timeout:** 30 s bastan. Si una llamada falla, no hay que reintentarla: la siguiente, un minuto después, recoge lo pendiente.
- **Copias:** se pueden lanzar varias de cada servicio. El estado está en DynamoDB, y la cola reparte los eventos entre ellas.

## CI

`.github/workflows/ci.yml` pasa los tests (un job por batería, cada uno con su propio entorno), comprueba los contratos de `contracts/openapi/` y construye las imágenes de Identidad, Perfiles y Reservas para comprobar que la app arranca dentro. No toca AWS ni secretos, y no hace falta configurar nada para que funcione. El workflow de despliegue puede ser otro archivo y reutilizar el `docker build` del job `imagenes`.
