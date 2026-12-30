"""Pruebas de carga de Identidad y Perfiles.

Contra los servicios en local (ver services/*/main.py), desde la raíz del repo:
    IDENTITY_URL=http://localhost:8000 PROFILES_URL=http://localhost:8001 \
        locust -f tools/locust/locustfile.py --headless -u 20 -r 5 -t 1m

Dos perfiles de usuario:
- `UsuarioDeLaApp`: se registra y entra una vez, y luego renueva el token, lee y edita su perfil.
- `SoloLogin`: solo hace login. Es el caso caro, porque cada login calcula Argon2id (~100 ms de CPU).

Si el primer login falla (p. ej. Identidad saturada), el usuario simulado no muere: cuenta el fallo
en el informe y lo vuelve a intentar en su siguiente tarea.

OJO: cada usuario simulado crea una cuenta nueva, y las cuentas no se borran nunca. Contra AWS,
solo en un entorno de pruebas.
"""
from __future__ import annotations

import base64
import json
import os
import uuid

from locust import HttpUser, between, task

IDENTITY_URL = os.environ.get("IDENTITY_URL", "http://localhost:8000").rstrip("/")
PROFILES_URL = os.environ.get("PROFILES_URL", "http://localhost:8001").rstrip("/")
PASSWORD = "clave-de-carga-1234"


class _ConCuenta(HttpUser):
    abstract = True
    host = IDENTITY_URL

    def on_start(self) -> None:
        self.email = f"carga-{uuid.uuid4().hex}@example.com"
        self.access: str | None = None
        self.client.post(f"{IDENTITY_URL}/auth/register", json={"email": self.email, "password": PASSWORD},
                         name="/auth/register")
        self.entrar()

    def entrar(self) -> bool:
        """El fallo queda en el informe; quien llama decide si lo repite."""
        with self.client.post(f"{IDENTITY_URL}/auth/login", json={"email": self.email, "password": PASSWORD},
                              name="/auth/login", catch_response=True) as respuesta:
            if respuesta.status_code != 200:
                respuesta.failure(f"login: {respuesta.status_code}")
                return False
            tokens = respuesta.json()
        self.access, self.refresh = tokens["access_token"], tokens["refresh_token"]
        return True


class UsuarioDeLaApp(_ConCuenta):
    weight = 3
    wait_time = between(1, 3)

    def on_start(self) -> None:
        self.user_ref: str | None = None
        super().on_start()
        self._con_sesion()

    def _con_sesion(self) -> bool:
        """Entra si aún no lo consiguió. La primera vez rellena el perfil, que reserva el correo en Identidad."""
        if self.access is None and not self.entrar():
            return False
        if self.user_ref is None:
            self.user_ref = _sub(self.access)
            self.editar(self.email)
        return True

    def editar(self, email: str) -> None:
        datos = {"full_name": "Usuaria de carga", "email": email, "phone": f"+346{uuid.uuid4().int % 10**8:08d}"}
        self.client.put(f"{PROFILES_URL}/profiles/{self.user_ref}", json=datos, headers=self._cabecera(),
                        name="/profiles/{user_ref} [PUT]")

    @task(5)
    def leer_perfil(self) -> None:
        if not self._con_sesion():
            return
        self.client.get(f"{PROFILES_URL}/profiles/{self.user_ref}", headers=self._cabecera(),
                        name="/profiles/{user_ref} [GET]")

    @task(2)
    def editar_telefono(self) -> None:
        if self._con_sesion():
            self.editar(self.email)

    @task(1)
    def renovar(self) -> None:
        if not self._con_sesion():
            return
        respuesta = self.client.post(f"{IDENTITY_URL}/auth/refresh", json={"refresh_token": self.refresh},
                                     name="/auth/refresh")
        if respuesta.status_code == 200:
            self.access = respuesta.json()["access_token"]

    def _cabecera(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access}"}


class SoloLogin(_ConCuenta):
    weight = 1
    wait_time = between(0.5, 1.5)

    @task
    def login(self) -> None:
        self.entrar()


def _sub(token: str) -> str:
    """El `user_ref` va en el token; leerlo sin verificar basta para saber la URL del perfil."""
    carga = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(carga + "=" * (-len(carga) % 4)))["sub"]
