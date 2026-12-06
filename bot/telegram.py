"""Avisos del bot al Telegram del dueño, y la charla con Sentry (el agente).

Desde el 2026-12-06 (decisión del dueño) también ESCUCHA, pero solo el chat enlazado y el grupo que el dueño
enlace con «/enlazar» (Sentry es ahí un miembro más; botones, solo el dueño). En privado, un mensaje que
empieza por «Sentry» abre la charla con el agente y lo que sigue va a él hasta media hora sin escribir; los
botones de sus propuestas (Aplicar / Descartar) llegan aquí. Nada
se ejecuta por un mensaje de texto: una operación se abre solo al pulsar su botón. Los mensajes de cualquier
otro chat se ignoran, y los que llegan con más de 10 minutos de retraso (el bot estuvo parado), también.

La clave del bot de Telegram la pone el dueño desde el panel y se guarda en `telegram.json` (fuera de
git, solo legible por el usuario). Para saber a qué chat escribir, el dueño le manda al bot un código
que enseña el panel: así nadie más puede quedarse con los avisos.

El envío va por una cola y un hilo aparte: una red lenta no frena el ciclo del bot. La clave va en la
dirección de la API (así lo pide Telegram), por eso de un fallo solo se registra el tipo, nunca el texto.
Los textos se arman con funciones puras para poder probarlos.
"""
from __future__ import annotations

import html
import logging
import os
import queue
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Optional

import requests

from bot import config

log = logging.getLogger("jorge.telegram")

NIVELES = ("todas", "importantes", "fuertes")          # qué avisos de patrones salen fuera
PREFS = {"activo": True, "nivel": "importantes", "operaciones": True, "resumen": True, "agente": True}
HORA_RESUMEN_UTC = 12
_PASA = {"todas": ("alta", "media", "baja"), "importantes": ("alta", "media"), "fuertes": ("alta",)}
_COLOR = {"alta": "🔴", "media": "🟠", "baja": "⚪"}
_FLECHA = {1: "↑ arriba", -1: "↓ abajo", 0: ""}
_MOTIVO = {"vela": "vela nueva", "mando_auto": "vuelta a automático", "mando_neutral": "mando «cubrir todo»",
           "mando_fuera": "mando «salir de todo»", "veto": "veto sobre una moneda", "ajustes": "cambio de ajustes",
           "reponer_garantia": "reponer garantía"}


def validar_prefs(d) -> dict:
    if not isinstance(d, dict) or not set(d) <= set(PREFS):
        raise ValueError("preferencias de Telegram no válidas")
    for k, v in d.items():
        if k == "nivel":
            if v not in NIVELES:
                raise ValueError("nivel de avisos desconocido")
        elif not isinstance(v, bool):
            raise ValueError("preferencias de Telegram no válidas")
    return d


def pasa(alerta: dict, nivel: str) -> bool:
    """¿Este aviso de patrón sale a Telegram con ese nivel? Los precios vigilados salen siempre."""
    if alerta.get("patron") == "nivel":
        return True
    return not alerta.get("callada") and alerta.get("fuerza") in _PASA.get(nivel, _PASA["importantes"])


# ── textos ────────────────────────────────────────────────────────────────────

def num(x, dec: Optional[int] = None) -> str:
    """Número a la española. Sin `dec`, los decimales que pide el tamaño del precio."""
    if x is None:
        return "—"
    x = float(x)
    if dec is None:
        a = abs(x)
        dec = 0 if a >= 10_000 else 2 if a >= 100 else 3 if a >= 1 else 5
    return f"{x:,.{dec}f}".replace(",", "§").replace(".", ",").replace("§", ".")


def con_signo(x, dec: int = 2) -> str:
    return ("+" if float(x) >= 0 else "−") + num(abs(float(x)), dec)


def moneda(simbolo: str) -> str:
    s = str(simbolo).split(":")[0].replace("/", "")
    return s[:-4] if s.endswith("USDT") else s


def _e(x) -> str:
    return html.escape(str(x), quote=False)


def texto_alerta(al: dict, catalogo: dict) -> str:
    if al.get("patron") == "nivel":
        nota = f"\n«{_e(al['nota'])}»" if al.get("nota") else ""
        return (f"🎯 <b>{moneda(al['simbolo'])} cruzó {num(al.get('nivel'))}</b>\n"
                f"Ahora está en {num(al['precio'])}. Es el precio que pediste vigilar.{nota}")
    c = catalogo.get(al["patron"], {})
    lado = al.get("lado", 0)
    lineas = [f"{_COLOR.get(al.get('fuerza'), '⚪')} <b>{moneda(al['simbolo'])} · {_e(c.get('nombre', al['patron']))}</b> {_FLECHA.get(lado, '')}".rstrip(),
              _e(c.get("que", ""))]
    fondo = {1: "alcista", -1: "bajista", 0: "sin dirección"}.get(al.get("fondo", 0), "sin dirección")
    lineas.append(f"Precio {num(al['precio'])} · fondo {fondo}")
    if lado and al.get("stop") is not None:
        lejos = abs(al["stop"] / al["precio"] - 1) * 100
        lineas.append(f"Stop orientativo {num(al['stop'])} (a {num(lejos, 1)} %)")
    p = al.get("previo")
    if lado and p and p.get("n"):
        lineas.append(f"Último mes: {p['n']} veces, {p['a_favor_pct']} % a favor a las 24 h, media {con_signo(p['media_pct'])} %")
    if c.get("medido"):
        lineas.append(f"<i>{_e(c['medido'])}</i>")
    return "\n".join(x for x in lineas if x)


def texto_cierre(fila: dict) -> str:
    por = {"stop": "saltó el stop", "objetivo": "llegó al objetivo", "liquidada": "la cuenta se quedó sin saldo"}.get(fila["motivo"], fila["motivo"])
    cara = "✅" if fila["neto"] > 0 else "❌"
    lado = "largo" if fila["lado"] > 0 else "corto"
    return (f"{cara} <b>Tu {lado} de {moneda(fila['simbolo'])} se cerró: {por}</b>\n"
            f"Entrada {num(fila['entrada'])} → salida {num(fila['salida'])}\n"
            f"Resultado {con_signo(fila['neto'])} USDT (cuenta manual, dinero ficticio)")


def texto_operaciones(hechas: list, motivo: str, patrimonio: Optional[float] = None, tope: int = 8) -> str:
    lineas = [f"🤖 <b>Jorge operó</b> · {_e(_MOTIVO.get(motivo, motivo))}"]
    for f in hechas[:tope]:
        pata = "contado" if f["pata"] == "contado" else "futuros"
        lineas.append(f"{'🟢 Compra' if f['lado'] == 'compra' else '🔻 Venta'} {moneda(f['simbolo'])} {pata} · {num(f['nocional'], 0)} USDT a {num(f['precio'])}")
    if len(hechas) > tope:
        lineas.append(f"… y {len(hechas) - tope} más")
    if patrimonio:
        lineas.append(f"Patrimonio {num(patrimonio, 2)} USDT (simulación)")
    return "\n".join(lineas)


def texto_resumen(i: dict, manual: dict, avisos_24h: int, cambio_24h: Optional[float]) -> str:
    """`i` = instantánea del bot; `manual` = la cuenta manual del asistente."""
    lineas = ["📊 <b>Resumen del día · Bot Jorge</b> (simulación)",
              f"Patrimonio {num(i['patrimonio'], 2)} USDT ({con_signo(i['ganancia_pct'])} % desde el inicio)"]
    if cambio_24h is not None:
        lineas.append(f"Últimas 24 h: {con_signo(cambio_24h)} %")
    lineas.append(f"Mando: {_e(i.get('mando', 'auto'))} · apuesta neta {num(100 * i.get('exposicion_neta', 0), 0)} %")
    n = len(manual.get("posiciones", []))
    lineas.append(f"Cuenta manual: {num(manual['patrimonio'], 2)} USDT ({con_signo(manual['ganancia'])}) · "
                  f"{n} {'operación abierta' if n == 1 else 'operaciones abiertas'}")
    lineas.append(f"Avisos en 24 h: {avisos_24h}")
    return "\n".join(lineas)


# ── envío ─────────────────────────────────────────────────────────────────────

RUTA = os.path.join(os.path.dirname(config.RUTA_BOT), "telegram.json")
_FORMA_CLAVE = re.compile(r"^\d{6,12}:[A-Za-z0-9_-]{30,}$")


def _por_red(token: str, metodo: str, datos: dict) -> dict:
    """Una llamada a la API. Los fallos salen sin texto: llevan la dirección, y la dirección lleva la clave."""
    try:
        return requests.post(f"https://api.telegram.org/bot{token}/{metodo}", json=datos, timeout=15).json()
    except Exception as e:
        raise ConnectionError(type(e).__name__) from None


class Telegram:
    def __init__(self, ruta: Optional[str] = RUTA, api: Optional[Callable] = None, hilo: bool = True):
        self.ruta = ruta
        self._api = api or _por_red
        g = config.leer_json(ruta) if ruta else {}
        self.token: str = g.get("token", "")
        self.chat = g.get("chat")
        self.bot: str = g.get("bot", "")
        self.codigo: str = g.get("codigo", "")
        self.nombre: str = g.get("nombre", "")
        self.resumen_dia: str = g.get("resumen_dia", "")
        self.offset: int = int(g.get("offset") or 0)        # último mensaje leído (+1), para no releer tras un reinicio
        self.grupo = g.get("grupo")                          # grupo enlazado por el dueño con /enlazar (Sentry habla ahí)
        self.grupo_nombre: str = g.get("grupo_nombre", "")
        self._cola: queue.Queue = queue.Queue(maxsize=200)
        self._ultimo: dict = {}
        self.fallos = 0
        if hilo:
            threading.Thread(target=self._bucle, name="telegram", daemon=True).start()

    # ── conexión ──

    @property
    def configurado(self) -> bool:
        return bool(self.token and self.chat)

    def estado(self) -> dict:
        """Para el panel. La clave no sale nunca."""
        return {"configurado": self.configurado, "bot": self.bot or None, "nombre": self.nombre or None,
                "codigo": self.codigo if self.token and not self.chat else None, "grupo": self.grupo_nombre or None}

    def guardar(self) -> None:
        if self.ruta:
            config.escribir_json(self.ruta, {"token": self.token, "chat": self.chat, "bot": self.bot,
                                             "codigo": self.codigo, "nombre": self.nombre, "resumen_dia": self.resumen_dia,
                                             "offset": self.offset, "grupo": self.grupo, "grupo_nombre": self.grupo_nombre})

    def poner_clave(self, token) -> dict:
        """Paso 1: comprueba la clave con Telegram y prepara el código que el dueño mandará al bot."""
        token = str(token or "").strip()
        if not _FORMA_CLAVE.match(token):
            raise ValueError("Eso no parece una clave de bot de Telegram. Cópiala entera de BotFather.")
        try:
            r = self._api(token, "getMe", {})
        except ConnectionError:
            raise ValueError("No pude hablar con Telegram ahora mismo. Prueba otra vez.") from None
        if not r.get("ok"):
            raise ValueError("Telegram no reconoce esa clave. Revisa que esté completa.")
        self.token, self.chat, self.bot, self.nombre = token, None, r["result"].get("username", ""), ""
        self.grupo, self.grupo_nombre = None, ""
        self.offset = 0                                   # otro bot: sus mensajes se cuentan desde cero
        self.codigo = f"{secrets.randbelow(900_000) + 100_000}"
        self.guardar()
        log.info("Telegram: clave nueva puesta para @%s; falta enlazar el chat", self.bot)
        return self.estado()

    def enlazar(self) -> dict:
        """Paso 2: busca el mensaje con el código entre lo que le han escrito al bot y se queda con ese chat."""
        if not self.token:
            raise ValueError("Primero pon la clave del bot.")
        try:
            r = self._api(self.token, "getUpdates", {"timeout": 0, "allowed_updates": ["message"]})
        except ConnectionError:
            raise ValueError("No pude hablar con Telegram ahora mismo. Prueba otra vez.") from None
        # El mensaje tiene que ser el código tal cual (o el «/start código» del enlace), en un chat privado.
        validos = (self.codigo, f"/start {self.codigo}") if self.codigo else ()
        chats = {}
        for u in r.get("result") or []:
            m = u.get("message") or {}
            chat = m.get("chat") or {}
            if chat.get("type") == "private" and str(m.get("text", "")).strip() in validos:
                chats[chat["id"]] = " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x) or chat.get("username") or ""
        if len(chats) > 1:   # dos personas con el mismo código: no se elige; clave y código nuevos
            self.codigo = f"{secrets.randbelow(900_000) + 100_000}"
            self.guardar()
            raise ValueError("El código llegó desde más de una cuenta. Por seguridad he generado otro: envía el nuevo.")
        if chats:
            (self.chat, self.nombre), = chats.items()
            self.codigo = ""
            self.guardar()
            log.info("Telegram: chat enlazado")
            self.enviar("✅ <b>Bot Jorge conectado.</b>\nA partir de ahora los avisos te llegan aquí. "
                        "Es todo simulación: dinero ficticio.")
            return self.estado()
        raise ValueError(f"Todavía no veo tu mensaje. Abre @{self.bot} en Telegram, pulsa Iniciar y envíale el código {self.codigo}.")

    def quitar(self) -> dict:
        self.token, self.chat, self.bot, self.codigo, self.nombre = "", None, "", "", ""
        self.grupo, self.grupo_nombre = None, ""
        self.guardar()
        log.info("Telegram: desconectado")
        return self.estado()

    def marcar_resumen(self, dia: str) -> None:
        self.resumen_dia = dia
        self.guardar()

    # ── mensajes ──

    def enviar(self, texto: str, clave: Optional[str] = None, cada_s: float = 3600, silencio: bool = False,
               botones: Optional[list] = None, destino=None) -> bool:
        """Encola un mensaje. `clave` agrupa los repetitivos: uno cada `cada_s` segundos como mucho.
        `botones`: filas de (texto, dato) que vuelven por `escuchar` al pulsarse. `destino`: el grupo enlazado
        (solo ese); sin él, el chat privado del dueño."""
        if destino is not None and destino != self.grupo:
            return False
        if not self.configurado:
            return False
        if clave is not None:
            ahora = time.time()
            if ahora - self._ultimo.get(clave, 0.0) < cada_s:
                return False
            self._ultimo[clave] = ahora
        try:
            self._cola.put_nowait((texto[:4000], silencio, botones, destino))
            return True
        except queue.Full:
            return False

    def vaciar(self) -> None:
        """Manda lo que haya en la cola, en este hilo (pruebas)."""
        while not self._cola.empty():
            self._uno(*self._cola.get_nowait(), pausa=0)

    # ── escuchar (solo el chat enlazado) ──

    def leer(self, espera: int = 0) -> list:
        """Lo nuevo del chat privado del dueño y de su grupo enlazado:
        [("texto", str, info) | ("otro", "", info) (voz, foto…) | ("boton", dato, (id_mensaje, id_pulsacion, chat))].
        `info`: {"chat", "grupo", "de", "dueño", "a_mi"}. Los botones, solo si los pulsa el dueño (a los demás se
        les contesta aquí que no). «/enlazar» del dueño en un grupo lo enlaza; «/desenlazar», lo suelta.
        Confirma lo leído a Telegram (offset) y lo guarda, para no releerlo tras un reinicio."""
        if not self.configurado:
            return []
        r = self._api(self.token, "getUpdates", {"timeout": espera, "offset": self.offset,
                                                 "allowed_updates": ["message", "callback_query"]})
        out = []
        ahora = time.time()
        yo = self.token.split(":", 1)[0]
        for u in r.get("result") or []:
            self.offset = max(self.offset, int(u.get("update_id", 0)) + 1)
            m, cb = u.get("message"), u.get("callback_query")
            if m:
                chat = m.get("chat") or {}
                de = m.get("from") or {}
                if ahora - float(m.get("date") or 0) > 600:
                    continue
                es_duenio = de.get("id") == self.chat
                orden = str(m.get("text") or "").strip().split("@", 1)[0].split(" ", 1)[0].lower()
                if chat.get("type") in ("group", "supergroup") and es_duenio and orden in ("/enlazar", "/desenlazar"):
                    self._enlazar_grupo(chat if orden == "/enlazar" else None, chat.get("id"))
                    continue
                if m.get("migrate_to_chat_id") and chat.get("id") == self.grupo:   # el grupo pasó a supergrupo
                    self.grupo = m["migrate_to_chat_id"]
                    continue
                if chat.get("id") == self.chat:
                    info = {"chat": self.chat, "grupo": False, "de": self.nombre, "dueño": True, "a_mi": True}
                    doc = m.get("document")
                    if doc and doc.get("file_id"):            # el dueño manda un archivo (la exportación del grupo)
                        out.append(("documento", str(doc["file_id"]),
                                    {**info, "nombre": str(doc.get("file_name") or ""), "tamaño": doc.get("file_size")}))
                        continue
                elif self.grupo is not None and chat.get("id") == self.grupo:
                    if de.get("is_bot"):
                        continue
                    resp = (m.get("reply_to_message") or {}).get("from") or {}
                    texto = str(m.get("text") or m.get("caption") or "")
                    info = {"chat": self.grupo, "grupo": True, "dueño": es_duenio, "id": m.get("message_id"),
                            "de_id": f"user{de.get('id')}" if de.get("id") else None,
                            "utc": datetime.fromtimestamp(float(m.get("date") or ahora), timezone.utc).isoformat(timespec="seconds"),
                            "resp": (m.get("reply_to_message") or {}).get("message_id"),
                            "de": " ".join(x for x in (de.get("first_name"), de.get("last_name")) if x) or de.get("username") or "",
                            "a_mi": str(resp.get("id")) == yo or (bool(self.bot) and f"@{self.bot}".lower() in texto.lower())}
                else:
                    continue
                if m.get("text") or m.get("caption"):
                    texto = str(m.get("text") or m["caption"])
                    if self.bot:
                        texto = re.sub(rf"@{re.escape(self.bot)}\b", "Sentry", texto, flags=re.I)
                    out.append(("texto", texto[:2000], info))
                elif not m.get("new_chat_members") and not m.get("left_chat_member"):
                    out.append(("otro", "", info))         # voz, foto sin texto, pegatina…
            elif cb:
                msg = cb.get("message") or {}
                chat = (msg.get("chat") or {}).get("id")
                if chat not in (self.chat, self.grupo) or chat is None:
                    continue
                if (cb.get("from") or {}).get("id") != self.chat:
                    try:
                        self._api(self.token, "answerCallbackQuery",
                                  {"callback_query_id": cb.get("id"), "text": "Solo el dueño puede confirmar esto."})
                    except Exception:
                        pass
                    continue
                out.append(("boton", str(cb.get("data") or ""), (msg.get("message_id"), cb.get("id"), chat)))
        if r.get("result"):
            self.guardar()
        return out

    def descargar(self, id_archivo: str, tope: int = 20 * 1024 * 1024) -> bytes:
        """Baja un archivo que mandaron al bot (Telegram no da más de 20 MB a un bot). Los fallos, sin la dirección:
        lleva la clave."""
        r = self._api(self.token, "getFile", {"file_id": id_archivo})
        ruta = (r.get("result") or {}).get("file_path")
        if not r.get("ok") or not ruta:
            raise ValueError("Telegram no me deja bajar ese archivo (¿pasa de 20 MB? mándalo comprimido en .zip)")
        try:
            resp = requests.get(f"https://api.telegram.org/file/bot{self.token}/{ruta}", timeout=120, stream=True)
            datos = b""
            for trozo in resp.iter_content(1 << 16):
                datos += trozo
                if len(datos) > tope:
                    raise ValueError("el archivo pasa de 20 MB: mándalo comprimido en .zip")
            resp.raise_for_status()
        except ValueError:
            raise
        except Exception as e:
            raise ConnectionError(type(e).__name__) from None
        return datos

    def _enlazar_grupo(self, chat: Optional[dict], id_chat) -> None:
        if chat is None:
            if id_chat == self.grupo:
                self.enviar("👋 Sentry deja este grupo: ya no leo ni contesto aquí.", destino=self.grupo)
                self.grupo, self.grupo_nombre = None, ""
                log.info("Telegram: grupo desenlazado")
            return
        self.grupo, self.grupo_nombre = chat.get("id"), str(chat.get("title") or "el grupo")[:80]
        log.info("Telegram: grupo enlazado")
        self.enviar("✅ <b>Sentry está en el grupo.</b>\nLlamadme por mi nombre («Sentry, …») o responded a un "
                    "mensaje mío. Puedo preparar operaciones, pero solo el dueño las confirma.", destino=self.grupo)

    def escribiendo(self, destino=None) -> None:
        """El «escribiendo…» de Telegram (dura ~5 s). Directo, sin la cola: si falla, da igual."""
        if not self.configurado or (destino is not None and destino != self.grupo):
            return
        try:
            self._api(self.token, "sendChatAction", {"chat_id": self.chat if destino is None else destino,
                                                     "action": "typing"})
        except Exception:
            pass

    def contestar_boton(self, ids, texto: str = "") -> None:
        """Quita los botones del mensaje pulsado y apaga el reloj de espera del botón."""
        id_mensaje, id_pulsacion = ids[0], ids[1]
        chat = ids[2] if len(ids) > 2 else self.chat
        for metodo, datos in (("answerCallbackQuery", {"callback_query_id": id_pulsacion, "text": texto[:190]}),
                              ("editMessageReplyMarkup", {"chat_id": chat, "message_id": id_mensaje,
                                                          "reply_markup": {"inline_keyboard": []}})):
            try:
                self._api(self.token, metodo, datos)
            except Exception as e:
                log.warning("Telegram: %s falló (%s)", metodo, type(e).__name__)

    def escuchar(self, manejar: Callable[[str, str, Optional[tuple]], None]) -> None:
        """Hilo que espera mensajes del dueño (espera larga) y se los pasa a `manejar`. Sin chat, duerme."""
        def bucle():
            fallos = 0
            while True:
                if not self.configurado:
                    time.sleep(30)
                    continue
                try:
                    cosas = self.leer(espera=10)
                    fallos = 0
                except Exception as e:
                    fallos += 1
                    if fallos in (1, 10, 100):
                        log.warning("Telegram: no pude leer mensajes (%s)", type(e).__name__)
                    time.sleep(min(60, 5 * fallos))
                    continue
                for tipo, dato, ids in cosas:
                    try:
                        manejar(tipo, dato, ids)
                    except Exception:
                        log.exception("Telegram: no pude atender un mensaje")
        threading.Thread(target=bucle, name="telegram-escucha", daemon=True).start()

    def _bucle(self) -> None:
        while True:
            self._uno(*self._cola.get())
            time.sleep(1.1)   # Telegram admite del orden de un mensaje por segundo a un mismo chat

    def _uno(self, texto: str, silencio: bool, botones: Optional[list] = None, destino=None, pausa: float = 5) -> None:
        datos = {"chat_id": self.chat if destino is None else destino, "text": texto, "parse_mode": "HTML",
                 "disable_web_page_preview": True, "disable_notification": silencio}
        if botones:
            datos["reply_markup"] = {"inline_keyboard": [[{"text": t, "callback_data": d[:64]} for t, d in fila]
                                                         for fila in botones]}
        for intento in range(3):
            try:
                r = self._api(self.token, "sendMessage", datos)
            except Exception as e:
                self.fallos += 1
                log.warning("Telegram no contestó (%s), intento %d", type(e).__name__, intento + 1)
                time.sleep(pausa * (intento + 1))
                continue
            if r.get("ok"):
                return
            espera = (r.get("parameters") or {}).get("retry_after")
            if not espera:
                self.fallos += 1
                log.warning("Telegram rechazó un mensaje (código %s)", r.get("error_code"))
                return
            time.sleep(min(float(espera), 60) if pausa else 0)
