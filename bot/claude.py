"""Clave de la API de Claude para el agente del bot. La pone el dueño desde el panel.

Se guarda en `.env.claude` (git lo ignora; el fichero queda solo legible por el usuario), como una línea
`ANTHROPIC_API_KEY=…`. Nunca se devuelve al panel ni se escribe en el registro. Al ponerla se comprueba
con dos llamadas: que Claude la reconoce (listar modelos, gratis) y que la cuenta tiene saldo (una
respuesta mínima). El saldo puede venir de los créditos mensuales del plan Max del dueño.
"""
from __future__ import annotations

import logging
import os
import re
import tempfile
from datetime import datetime, timezone
from typing import Callable, Optional

from bot import config

log = logging.getLogger("jorge.claude")

RUTA = os.path.join(os.path.dirname(config.RUTA_BOT), ".env.claude")
MODELO = "claude-opus-5-5"
_FORMA_CLAVE = re.compile(r"^sk-ant-[A-Za-z0-9_-]{20,}$")
_NOMBRE = "ANTHROPIC_API_KEY"


def _comprobar_por_red(clave: str) -> str:
    """'ok' | 'mala' | 'sin_espacio' | 'sin_saldo' | 'sin_red'. Los fallos se reducen a una palabra: nada de texto ajeno."""
    import anthropic
    cliente = anthropic.Anthropic(api_key=clave, max_retries=1, timeout=30)
    try:
        cliente.models.list(limit=1)
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError):
        return "mala"
    except anthropic.APIConnectionError:
        return "sin_red"
    except anthropic.BadRequestError as e:
        if "workspace" in str(getattr(e, "message", "")).lower():
            return "sin_espacio"     # clave de organización sin espacio de trabajo
        raise ConnectionError("BadRequestError") from None
    except anthropic.APIStatusError as e:
        raise ConnectionError(f"HTTP {e.status_code}") from None
    try:
        cliente.messages.create(model=MODELO, max_tokens=64, output_config={"effort": "low"},
                                messages=[{"role": "user", "content": "Responde solo: ok"}])
    except anthropic.BadRequestError as e:
        if "credit" in str(getattr(e, "message", "")).lower():
            return "sin_saldo"
        raise ConnectionError("BadRequestError") from None
    except anthropic.APIConnectionError:
        return "sin_red"
    except anthropic.APIStatusError as e:
        raise ConnectionError(f"HTTP {e.status_code}") from None
    return "ok"


def leer(ruta: str = RUTA) -> str:
    try:
        with open(ruta, encoding="utf-8") as fh:
            for linea in fh:
                k, _, v = linea.strip().partition("=")
                if k == _NOMBRE:
                    return v.strip()
    except FileNotFoundError:
        pass
    return ""


def _escribir(ruta: str, clave: str) -> None:
    carpeta = os.path.dirname(os.path.abspath(ruta))
    fd, tmp = tempfile.mkstemp(dir=carpeta, prefix=".tmp_claude_")   # mkstemp: permisos 600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(f"{_NOMBRE}={clave}\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, ruta)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


class ClaveClaude:
    def __init__(self, ruta: Optional[str] = RUTA, comprobar: Optional[Callable[[str], str]] = None):
        self.ruta = ruta
        self._comprobar = comprobar or _comprobar_por_red
        self.clave = leer(ruta) if ruta else ""
        self.saldo: Optional[bool] = None
        self.comprobada: Optional[str] = None

    @property
    def configurada(self) -> bool:
        return bool(self.clave)

    def estado(self) -> dict:
        """Para el panel. La clave no sale nunca."""
        return {"configurada": self.configurada, "saldo": self.saldo, "comprobada": self.comprobada}

    def _probar(self, clave: str) -> str:
        try:
            r = self._comprobar(clave)
        except ConnectionError as e:
            log.warning("Claude: la comprobación falló (%s)", e)
            raise ValueError("Claude contestó con un error inesperado. Prueba otra vez en un rato.") from None
        if r == "sin_red":
            raise ValueError("No pude hablar con Claude ahora mismo. Prueba otra vez.")
        if r == "sin_espacio":
            raise ValueError("Esa clave no es de un espacio de trabajo. En la consola, crea un espacio de trabajo "
                             "(Workspaces), y dentro de él una clave nueva.")
        if r == "mala":
            raise ValueError("Claude no reconoce esa clave. Revisa que esté completa.")
        self.saldo = r == "ok"
        self.comprobada = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return r

    def poner_clave(self, clave) -> dict:
        clave = str(clave or "").strip()
        if not _FORMA_CLAVE.match(clave):
            raise ValueError("Eso no parece una clave de Claude. Empieza por «sk-ant-»: cópiala entera.")
        r = self._probar(clave)
        self.clave = clave
        if self.ruta:
            _escribir(self.ruta, clave)
        log.info("Claude: clave nueva guardada (%s)", "con saldo" if r == "ok" else "SIN saldo todavía")
        return self.estado()

    def comprobar(self) -> dict:
        if not self.clave:
            raise ValueError("Todavía no hay clave de Claude")
        self._probar(self.clave)
        return self.estado()

    def quitar(self) -> dict:
        self.clave, self.saldo, self.comprobada = "", None, None
        if self.ruta and os.path.exists(self.ruta):
            os.unlink(self.ruta)
        log.info("Claude: clave quitada")
        return self.estado()
