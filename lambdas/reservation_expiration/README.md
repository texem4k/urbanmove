# L1 `reservation-expiration`

Cada minuto pide a Reservas que caduque las reservas vencidas (plan §6). Quien caduca y emite `ReservationExpired` es Reservas; L1 solo le avisa. Sin L1, una reserva vencida queda libre en cuanto alguien vuelve a reservar ese vehículo, pero si nadie lo hace, Disponibilidad lo sigue mostrando como `RESERVED` (ver «Doble reserva» en `services/reservations/README.md`).

## Qué hace

1. Firma un token de servicio de 60 s con `EXPIRATION_TOKEN_KEY` y el emisor `ISSUER_RESERVATION_EXPIRATION` (`shared/urbanmove_shared/service_token.py`). Uno por llamada.
2. `POST <RESERVATIONS_URL>/reservations/expire-due`, sin cuerpo, con el token en `X-Service-Token` y el id de la ejecución (`aws_request_id`) en `X-Correlation-ID`. Ese id sale también en cada línea de log de la ejecución, así que se puede buscar en los de Reservas. No sigue redirecciones, y no guarda conexiones de una ejecución a otra.
3. Solo acepta un 200 con `{"expired": n}`, siendo `n` un entero >= 0, en como mucho 1 KB. Emite la métrica `ReservationsExpired` con `n` (también con 0: si deja de llegar, L1 no se está ejecutando) y devuelve `{"expired": n}`.

Reservas caduca como mucho 500 por llamada y se para a los 10 s; el resto, en la siguiente.

**Tiempos** (`TIMEOUTS` y `PLAZO_TOTAL_SEGUNDOS` en `handler.py`): 3 s para conectar y enviar, 12 s esperando la respuesta (más que los 10 s que Reservas puede tardar) y un plazo total de 15 s para leerla. Lo peor son 27 s, por debajo de los 30 s de la Lambda: así el fallo lo da la llamada, con su motivo, y no AWS cortando la ejecución. Un test (`tests/test_ttl.py`) comprueba que estos números siguen cuadrando con los de Reservas.

**Si falla** (Reservas no responde, se pasa de esos tiempos, la respuesta es demasiado grande o no es la esperada), lanza `ExpirationFailed` con el motivo: la Lambda lo registra y cuenta en su métrica `Errors`. No se reintenta (`maximum_retry_attempts = 0` en la invocación asíncrona, ver `docs/infra_owner_a.md`): la ejecución del minuto siguiente recoge lo pendiente, y Reservas no caduca nada dos veces. Si falla por tiempo, Reservas puede haber caducado reservas igualmente. Los errores nunca llevan el token ni el cuerpo de la respuesta.

La configuración se lee una vez por entorno de ejecución. Si es incorrecta, cada ejecución falla con `ConfigError`; en cuanto se corrige, la siguiente funciona.

## Configuración

| Variable | Obligatoria | Descripción |
| :--- | :--- | :--- |
| `BACKEND` | Sí | `aws` en la Lambda. Con `memory`, las métricas se quedan en memoria y se acepta la clave de ejemplo |
| `RESERVATIONS_URL` | Sí | `http(s)://host[:puerto]` de Reservas, p. ej. la del balanceador, **sin ruta ni parámetros** (se rechaza: la llamada acabaría en un 404) |
| `EXPIRATION_TOKEN_KEY` | Sí | La misma que Reservas. Al menos 32 bytes; con `aws`, no puede ser la de `.env.example` |
| `ENVIRONMENT` | Con `aws` | La dimensión `environment` de la métrica. Sin ella saldría `local` y la alarma de este entorno no la vería |
| `LOG_LEVEL` | No | Como en el resto (`shared/urbanmove_shared/config.py`) |

El despliegue (zip, EventBridge, reintentos, alarmas, red, cambio de clave) está en `docs/infra_owner_a.md`.

## Código

- `handler.py`: `expire_due` hace la llamada y comprueba la respuesta; `run` fija el `correlation_id` y añade la métrica y el log; `build` lee la configuración; `lambda_handler` es el punto de entrada (`handler.lambda_handler`).

## Tests

```
.venv/bin/python -m pytest lambdas/reservation_expiration
```

- `tests/test_handler.py`: contra un Reservas de mentira (`httpx.MockTransport`). La petición, el token (que Reservas aceptaría) y el `X-Correlation-ID`; cada respuesta inesperada (estados, redirección, JSON raro o anidado, demasiado grande), la falta de conexión, el timeout y la respuesta a goteo que pasa del plazo total; la métrica, también la línea EMF con `BACKEND=aws`; la configuración; y el punto de entrada (una sola configuración por entorno, el id de cada ejecución, y que funcione en cuanto se corrige la configuración).
- `tests/test_ttl.py`: el test del TTL, contra el Reservas real en memoria con la hora controlada. A los 59 s no caduca nada y a los 61 s sí, con su `ReservationExpired`; repetirlo no caduca nada más; la reserva siguiente del vehículo entra sin tener que caducar la anterior (la liberó L1); una confirmada caduca con su nuevo plazo; con otra clave, Reservas responde 401 y L1 falla. También, que los tiempos de L1 cuadran con los de Reservas. Si cambia el contrato entre los dos, falla aquí.

## Empaquetado

```
PYTHON=.venv/bin/python tools/ci/package_lambda.sh reservation_expiration
```

Genera `build/lambdas/reservation_expiration.zip` con `handler.py`, los `.py` de `urbanmove_shared` y las dependencias de `requirements.lock` (comprobando sus hashes), para `python3.12` en `x86_64`. Para probar el zip como lo hace la CI: descomprimirlo en una carpeta y `python3.12 -I tools/ci/smoke_lambda.py reservation_expiration <carpeta>`. Las dependencias, y cómo regenerar el lock, en `docs/dependencies.md`.

Para probar L1 en local contra Reservas arrancado como dice `services/reservations/README.md` (en la misma terminal, con sus variables exportadas):

```
RESERVATIONS_URL=http://localhost:8002 PYTHONPATH=lambdas/reservation_expiration:shared \
  .venv/bin/python -c "import handler; print(handler.lambda_handler({}, None))"
```
