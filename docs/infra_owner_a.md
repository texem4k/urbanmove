# Infraestructura de Identidad, Perfiles, Reservas y L1 (para B)

Lo que necesitan `services/identity`, `services/profiles`, `services/reservations` y la Lambda `lambdas/reservation_expiration` para desplegarse en AWS. El código ya funciona con `BACKEND=aws`, probado contra `moto`. Falta el Terraform y el workflow de despliegue, que son de B. `<p>` es `RESOURCE_PREFIX` (p. ej. `um-texe-`).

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
- **Copias:** se pueden lanzar varias de cada servicio. El estado está en DynamoDB, y la cola reparte los eventos entre ellas.

## Lambda L1 (`reservation-expiration`)

Código en `lambdas/reservation_expiration/` (ver su README). Cada minuto pide a Reservas que caduque las reservas vencidas; quien caduca y emite `ReservationExpired` es Reservas.

- **Zip:** `tools/ci/package_lambda.sh reservation_expiration` genera `build/lambdas/reservation_expiration.zip` (unos 650 KB), con el handler, los `.py` de `shared` y las dependencias del lock, comprobando sus hashes. Necesita red. Con el mismo árbol de trabajo y la misma versión de Python sale el mismo zip. El job `lambdas` de la CI lo construye y lo ejecuta con Python 3.12.
  - En Terraform: construirlo antes del `plan` y pasarlo con `filename` y `source_code_hash = filebase64sha256(...)`, para que la función se actualice solo cuando cambia el zip.
- **Función:** nombre `<p>reservation-expiration`, runtime `python3.12`, arquitectura `x86_64`, handler `handler.lambda_handler`, 128 MB, **timeout de 30 s**. Rol: `LabRole`. **Sin VPC**, como el resto de Lambdas (plan §1).
  - La llamada a Reservas dura como mucho 27 s: 3 s para conectar, 12 s esperando la respuesta y un plazo total de 15 s para leerla (ver `TIMEOUTS` en `handler.py`). Así el fallo lo da la llamada, con su motivo, y no AWS cortando la ejecución.
  - Log group `/aws/lambda/<p>reservation-expiration`, con la retención que uséis en el resto. Ahí llegan los logs y la métrica.
- **Programación:** regla de EventBridge `rate(1 minute)` con destino la función, y `aws_lambda_permission` con principal `events.amazonaws.com` y `source_arn` la regla, o la regla no puede invocarla.
- **Reintentos, obligatorio:** `aws_lambda_function_event_invoke_config` con **`maximum_retry_attempts = 0`** y `maximum_event_age_in_seconds = 60`. EventBridge invoca la Lambda de forma asíncrona, y cuando la función falla quien reintenta es Lambda (2 veces por defecto), no EventBridge: el `retry_policy` del destino de la regla solo cubre los fallos de entrega, y es opcional. Sin reintentos, la siguiente ejecución, un minuto después, recoge lo pendiente; Reservas no caduca nada dos veces.
- **Variables:**

  | Variable | Valor |
  | :--- | :--- |
  | `BACKEND` | `aws`. Obligatoria: sin ella la Lambda no arranca |
  | `ENVIRONMENT` | Obligatoria con `aws`: es la dimensión `environment` de la métrica (p. ej. `dev`) |
  | `RESERVATIONS_URL` | La URL del balanceador, `http(s)://<dns del ALB>`, **sin ruta ni parámetros** (se rechaza). La Lambda añade `/reservations/expire-due` |
  | `EXPIRATION_TOKEN_KEY` | Del mismo parámetro SSM que Reservas. Se rechaza si es corta o la de `.env.example` |
  | `LOG_LEVEL` | Opcional, como en las tareas |

  **No definir** `SERVICE_NAME` ni `METRICS_NAMESPACE`: cambiarían la dimensión `service` y el namespace que usan las alarmas de abajo.
- **Red:** sin VPC, la Lambda no tiene IP fija, así que el balanceador tiene que ser *internet-facing* y aceptar tráfico de cualquier IP en su puerto, y su regla tiene que llevar `/reservations/expire-due` (o `/reservations*`) a Reservas.
- **Llamada:** `POST /reservations/expire-due`, sin cuerpo, con la cabecera `X-Service-Token`: un token de 60 s firmado con `EXPIRATION_TOKEN_KEY` y el emisor `ISSUER_RESERVATION_EXPIRATION` de `shared/urbanmove_shared/service_token.py`, uno por llamada. Con `X-Correlation-ID` igual al id de la ejecución (`aws_request_id`), que también sale en sus logs. Responde `{"expired": n}`; Reservas caduca como mucho 500 por llamada y se para a los 10 s, el resto en la siguiente.
- **Alarmas:**
  - Sobre `Errors` de la función (p. ej. 5 minutos seguidos con fallos): Reservas no responde, o la clave no coincide.
  - Sobre la **falta** de `ReservationsExpired` (namespace `UrbanMove`, dimensiones `service=reservation-expiration` y `environment`), con `treat_missing_data = "breaching"`. Se emite en cada ejecución correcta, también con 0: si deja de llegar, L1 no se está ejecutando (regla desactivada, permiso que falta...), y eso `Errors` no lo ve.
- **Ejecuciones a la vez:** no hace falta limitarlas (*reserved concurrency*). Si una tarda y se solapa con la siguiente, no pasa nada: Reservas vuelve a leer cada reserva antes de caducarla. Y en AWS Academy el margen de ejecuciones simultáneas de la cuenta es pequeño como para reservar parte.
- **Sin DLQ ni concurrencia reservada**, aunque el plan (§6) las pide para todas las Lambdas: L1 no procesa mensajes que se puedan perder, solo avisa, y lo que no haga una ejecución lo hace la siguiente. Pendiente de confirmar con el equipo.
- **La clave:** aleatoria (`python -c "import secrets; print(secrets.token_urlsafe(48))"`), nunca una frase: con un token capturado se puede intentar adivinar offline. Para cambiarla, actualizar el parámetro SSM, aplicar Terraform (la Lambda la toma enseguida) y reiniciar las tareas de Reservas (`force_new_deployment`). Mientras tanto L1 recibe 401 y cuenta en `Errors`; en cuanto coinciden, la siguiente ejecución recoge lo pendiente.
- **Sin HTTPS, el token viaja en claro.** Con AWS Academy no suele haber dominio ni certificado. Quien lo capture puede reutilizarlo durante 60 s, y solo para pedir que se caduquen reservas que ya vencieron, que es lo que haría L1 de todos modos (como mucho, muchas llamadas seguidas: lecturas de DynamoDB). Si el balanceador tiene HTTPS, usar `https://` en `RESERVATIONS_URL`.

## CI

`.github/workflows/ci.yml` pasa los tests (un job por batería, cada uno con su propio entorno), comprueba los contratos de `contracts/openapi/`, construye las imágenes de Identidad, Perfiles y Reservas para comprobar que la app arranca dentro, y construye el zip de cada Lambda que tenga `requirements.lock` (hoy L1) para ejecutarlo con Python 3.12. No toca AWS ni secretos, y no hace falta configurar nada para que funcione. El workflow de despliegue puede ser otro archivo y reutilizar el `docker build` del job `imagenes` y `tools/ci/package_lambda.sh` del job `lambdas`.
