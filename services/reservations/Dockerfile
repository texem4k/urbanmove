# Se construye desde la raíz del repo, porque necesita shared/:
#   podman build -f services/reservations/Dockerfile -t urbanmove-reservations .
# Por digest: la misma imagen base en cada build. Para actualizarla, cambiar el digest y regenerar
# los requirements.lock (tools/ci/lock.sh).
FROM python:3.12-slim@sha256:c0f2c86bffc717a7b42cb53ff6022ff5f51f25f355ef496fca4b06b316e78fcd

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOST=0.0.0.0 PORT=8000
WORKDIR /app

# Primero las dependencias: si solo cambia el código, esta capa se reutiliza. Del lock, con las indirectas
# también fijas (setuptools incluido), sin que pip pueda añadir nada que no esté en él y comprobando el hash
# de cada fichero descargado.
COPY services/reservations/requirements.lock services/reservations/requirements.lock
RUN pip install --no-deps --require-hashes -r services/reservations/requirements.lock && pip check
# shared se monta solo para instalarlo, así su código fuente no queda en la imagen.
# Sin extras ni aislamiento: sus dependencias ya están arriba, y así no descarga otro setuptools.
RUN --mount=type=bind,source=shared,target=/tmp/shared,rw pip install --no-deps --no-build-isolation /tmp/shared
COPY services/reservations services/reservations

# Sin privilegios: si alguien toma el proceso, no es root dentro del contenedor.
RUN useradd --system --uid 10001 --no-create-home app
USER 10001

EXPOSE 8000
# Para podman y docker. ECS no lo lee: la comprobación va en la definición de la tarea (docs/infra_owner_a.md).
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"]
CMD ["python", "-m", "services.reservations.main"]
