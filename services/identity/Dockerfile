# Se construye desde la raíz del repo, porque necesita shared/:
#   podman build -f services/identity/Dockerfile -t urbanmove-identity .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOST=0.0.0.0 PORT=8000
WORKDIR /app

# Primero las dependencias: si solo cambia el código, esta capa se reutiliza.
COPY services/identity/requirements.txt services/identity/requirements.txt
RUN pip install -r services/identity/requirements.txt
# shared se monta solo para instalarlo, así su código fuente no queda en la imagen.
# Sin extras: sus dependencias ya están arriba con versión fija.
RUN --mount=type=bind,source=shared,target=/tmp/shared,rw pip install /tmp/shared
COPY services/identity services/identity

# Sin privilegios: si alguien toma el proceso, no es root dentro del contenedor.
RUN useradd --system --uid 10001 --no-create-home app
USER 10001

EXPOSE 8000
# Para podman y docker. ECS no lo lee: la comprobación va en la definición de la tarea (docs/infra_owner_a.md).
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"]
CMD ["python", "-m", "services.identity.main"]
