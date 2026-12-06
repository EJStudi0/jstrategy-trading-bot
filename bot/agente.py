"""El agente de Jorge: Claude estudia la estrategia del bot y el mercado en vivo, y PROPONE.

Qué hace (decisión del dueño, 2026-12-05):
- Una vez al día (y otra si el mercado da un tirón fuerte, o si el dueño lo pide desde el panel) abre una
  sesión de Claude (Managed Agents de Anthropic, modelo Opus). Claude lee el estado de Jorge, Centinela, la
  cuenta manual, las velas y los avisos de patrones con herramientas que ejecuta ESTE proceso, busca datos en
  la web (solo en las webs de la lista) y deja propuestas e informe.
- Propuestas: vetos por moneda, operaciones en la cuenta manual, precios a vigilar e ideas de mejora de
  reglas. NINGUNA se aplica sola: el dueño pulsa «Aplicar» en el panel. Las ideas de reglas van a una lista
  y solo entran en el bot si pasan diseño y prueba (frontera de `investigacion/comun.py`).
- Cada propuesta con dirección se puntúa sola a las 24 h y a los 7 días (marcador).
- Se mejora a sí mismo con un cuaderno: hipótesis (las escribe cuando quiere) y lecciones (solo en el repaso
  semanal y solo con al menos 30 propuestas puntuadas detrás).

Candados que el agente no puede tocar porque están en este código: solo simulación; tope de gasto por
sesión y al mes; límites de tamaño, stop obligatorio y duración de los vetos; nada se aplica sin el dueño.

La red (Anthropic) va en un hilo aparte: el ciclo del bot no espera nunca al agente.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Optional

from bot import config, patrones, puente_centinela

log = logging.getLogger("jorge.agente")

RUTA = os.path.join(config.RAIZ, "estado_agente.json")
MODELO = {"id": "claude-opus-5-5", "effort": "high"}
NOMBRE = "Analista de Jorge"

HORA_DIARIO_UTC = 13            # tras Asia y Europa, antes de que abra Nueva York
DIA_REPASO = 6                  # domingo (lunes = 0)
HORA_REPASO_UTC = 15
TIRON_PCT = 5.0                 # BTC se mueve un 5 % en 4 h: análisis extra (uno al día como mucho)
MANUALES_AL_DIA = 3             # «Analizar ahora» desde el panel

PRESUPUESTO_CENT = {"diario": 150, "extra": 100, "manual": 100, "repaso": 100}   # tope duro por sesión
TOPE_MES_USD = 15.0             # por debajo del límite del espacio de trabajo en la consola
MAX_MINUTOS = 20                # tiempo máximo de una sesión; luego se interrumpe

MAX_PROPUESTAS = 5              # por sesión
MIN_LECCIONES = 30              # propuestas puntuadas antes de poder reescribir lecciones
TIPOS = ("veto", "operacion", "vigilar", "idea")
VETOS = ("congelar", "cubrir", "cerrar")
MAX_VETO_H = 72
MAX_OPERACION_PCT = 0.10        # del patrimonio de la cuenta manual
MAX_STOP_PCT = 0.08
CADUCA_H = {"operacion": 4, "veto": 12, "vigilar": 24}   # pasado esto ya no se puede aplicar
H24, D7 = 24 * 3600_000, 7 * 24 * 3600_000

# Webs que puede consultar (noticias, datos de derivados, flujos, macro). El agente no sale de aquí.
SITIOS = sorted({
    "coindesk.com", "theblock.co", "cointelegraph.com", "decrypt.co", "blockworks.co",
    "bloomberg.com", "cnbc.com", "yahoo.com",
    "coinglass.com", "farside.co.uk", "sosovalue.com", "alternative.me", "coingecko.com",
    "coinmarketcap.com", "tradingview.com", "investing.com", "tradingeconomics.com", "forexfactory.com",
    "federalreserve.gov", "bls.gov", "sec.gov", "cmegroup.com", "deribit.com", "glassnode.com",
    "cryptoquant.com", "defillama.com", "messari.io", "kaiko.com", "binance.com", "okx.com",
    "bitget.com", "bybit.com", "coinbase.com", "cryptopanic.com",
})

SISTEMA = """Eres el analista de Bot Jorge, un bot de criptomonedas que opera en SIMULACIÓN (dinero ficticio).
Trabajas para su dueño, que habla español y quiere ganancias pequeñas y constantes que se compongan.

Tu trabajo:
1. Entender la estrategia de Jorge (herramienta estrategia_jorge): es tendencia en velas de 4 h con la base
   cubierta en futuros, medida con datos de diseño y una prueba única. Respeta lo medido: muchas ideas ya se
   probaron y se descartaron.
2. Leer el mercado con datos en vivo: el estado del bot, velas, avisos de patrones y la web (noticias,
   liquidaciones, financiación, interés abierto, flujos de ETF, agenda macro). Sé crítico: separa hechos con
   fuente de opiniones, y di cuándo no sabes.
3. Proponer, solo si hay motivo claro. «Hoy no propongo nada» es una respuesta válida y a menudo la mejor.
   Tipos: veto (que el bot no toque, cubra o salga de una moneda unas horas), operacion (en la cuenta manual
   del dueño, con stop obligatorio), vigilar (avisar si una moneda cruza un precio) e idea (mejora de una regla
   de Jorge, con hipótesis y cómo medirla). Nada se aplica solo: el dueño decide con un botón.
4. Aprender: lee tu historial y tu marcador antes de proponer. Tus propuestas se puntúan solas a 24 h y 7 días.
   Apunta hipótesis en tu cuaderno; las lecciones solo se reescriben en el repaso semanal y con datos
   suficientes. Con pocas propuestas, casi todo es azar: no saques conclusiones de dos aciertos.

Reglas que no se discuten:
- Nunca dinero real. Nunca prometas ganancias.
- Una idea de regla nueva NO se valida mirando el último mes: se diseña con datos anteriores a 2024 y se prueba
  una sola vez con los posteriores. Proponla como idea; no la presentes como probada.
- Cita las fuentes (URL) de los datos que uses en cada propuesta.
- Termina SIEMPRE llamando a publicar_informe con un informe corto en español llano, sin jerga, que el dueño
  pueda leer en el teléfono: qué pasa en el mercado, qué piensas, qué propones y por qué.
"""

HERRAMIENTAS = [
    {"name": "estrategia_jorge", "description": "Cómo decide Jorge, cuánto rinde medido, ideas ya probadas y descartadas.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "estado_jorge", "description": "Estado actual del bot: patrimonio, mando, vetos, y por moneda precio, base, cobertura, exposición y lo que pide la estrategia.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "estado_centinela", "description": "Estado de Centinela, el segundo bot (Bitcoin al contado, sigue la tendencia).",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "cuenta_manual", "description": "La cuenta manual del dueño (aparte del bot): patrimonio, posiciones abiertas y últimas cerradas.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "velas", "description": "Velas cerradas de una moneda. Filas [utc, apertura, máximo, mínimo, cierre, volumen].",
     "input_schema": {"type": "object", "properties": {
         "simbolo": {"type": "string", "description": "p. ej. BTCUSDT"},
         "intervalo": {"type": "string", "enum": ["30m", "4h"]},
         "n": {"type": "integer", "minimum": 10, "maximum": 200}}, "required": ["simbolo", "intervalo"]}},
    {"name": "avisos_recientes", "description": "Avisos de patrones del asistente en las últimas horas y el marcador de cada patrón.",
     "input_schema": {"type": "object", "properties": {"horas": {"type": "integer", "minimum": 1, "maximum": 72}}}},
    {"name": "mi_historial", "description": "Tus propuestas anteriores con su resultado, tu marcador, tu cuaderno (lecciones e hipótesis) y tus ideas.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "proponer", "description": (
        "Deja UNA propuesta para el dueño (máximo 5 por sesión). Campos según el tipo: "
        "veto -> simbolo, modo (congelar|cubrir|cerrar), horas (1-72); "
        "operacion -> simbolo, lado (1 largo, -1 corto), usdt, stop (obligatorio), objetivo (opcional); "
        "vigilar -> simbolo, precio, nota; idea -> titulo, hipotesis, como_medirla. "
        "Siempre: razon (corta, en español llano) y fuentes (URL). Si tiene dirección, sesgo -1/0/1 y horizonte_h."),
     "input_schema": {"type": "object", "properties": {
         "tipo": {"type": "string", "enum": list(TIPOS)},
         "simbolo": {"type": "string"}, "sesgo": {"type": "integer", "enum": [-1, 0, 1]},
         "horizonte_h": {"type": "integer", "minimum": 4, "maximum": 168},
         "confianza": {"type": "string", "enum": ["baja", "media", "alta"]},
         "razon": {"type": "string"}, "fuentes": {"type": "array", "items": {"type": "string"}},
         "modo": {"type": "string", "enum": list(VETOS)}, "horas": {"type": "number"},
         "lado": {"type": "integer", "enum": [-1, 1]}, "usdt": {"type": "number"},
         "stop": {"type": "number"}, "objetivo": {"type": "number"},
         "precio": {"type": "number"}, "nota": {"type": "string"},
         "titulo": {"type": "string"}, "hipotesis": {"type": "string"}, "como_medirla": {"type": "string"}},
         "required": ["tipo", "razon"]}},
    {"name": "guardar_cuaderno", "description": (
        "Reescribe tu cuaderno. 'hipotesis' cuando quieras. 'lecciones' solo en el repaso semanal y con al menos "
        f"{MIN_LECCIONES} propuestas puntuadas."),
     "input_schema": {"type": "object", "properties": {
         "hipotesis": {"type": "string"}, "lecciones": {"type": "string"}}}},
    {"name": "publicar_informe", "description": "Publica el informe final para el dueño (panel y Telegram). Llámala una vez, al final.",
     "input_schema": {"type": "object", "properties": {
         "titular": {"type": "string", "description": "Una línea"},
         "texto": {"type": "string", "description": "Informe corto en español llano"}},
         "required": ["titular", "texto"]}},
]


def _utc(ms: Optional[float] = None) -> str:
    t = datetime.now(timezone.utc) if ms is None else datetime.fromtimestamp(ms / 1000, timezone.utc)
    return t.isoformat(timespec="seconds")


def _ahora_ms() -> int:
    return int(time.time() * 1000)


def _json(x) -> str:
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"), default=str)


def _red(x, d: int = 6):
    return None if x is None else round(float(x), d)


def herramientas_agente() -> list:
    """Herramientas del agente: solo la web (en las webs de la lista) y las nuestras. Nada del contenedor."""
    web = {"permission_policy": {"type": "always_allow"}, "enabled": True, "allowed_domains": SITIOS}
    return [{
        "type": "agent_toolset_20260401",
        "default_config": {"enabled": False, "permission_policy": {"type": "always_ask"}},
        "configs": [{"name": n, "enabled": False} for n in ("bash", "read", "write", "edit", "glob", "grep")]
        + [{"name": "web_search", **web}, {"name": "web_fetch", **web, "max_content_tokens": 20000}],
    }] + [{"type": "custom", **h} for h in HERRAMIENTAS]


def entorno_config() -> dict:
    hosts = []
    for s in SITIOS:
        hosts += [s, f"*.{s}"]
    return {"type": "cloud", "networking": {"type": "limited", "allowed_hosts": hosts}}


def huella_config() -> str:
    x = _json({"m": MODELO, "s": SISTEMA, "t": herramientas_agente(), "e": entorno_config(), "n": NOMBRE})
    return hashlib.sha256(x.encode()).hexdigest()[:16]


def secciones_readme(texto: str, titulos=("Qué hace", "Cuánto rinde, medido", "Ideas probadas y descartadas",
                                          "Las reglas de Jorge, comprobadas una por una", "Antes de pensar en dinero real")) -> str:
    partes = re.split(r"(?m)^## ", texto)
    return "\n\n".join("## " + p.strip() for p in partes[1:] if p.split("\n", 1)[0].strip() in titulos)


class Agente:
    def __init__(self, bot, ruta: Optional[str] = RUTA, cliente: Optional[Callable] = None):
        """`cliente(clave)` devuelve un cliente de Anthropic; en pruebas, uno de mentira."""
        self.bot = bot
        self.ruta = ruta
        self._cliente = cliente
        self.lock = threading.RLock()
        g = config.leer_json(ruta) if ruta else {}
        self.activo: bool = g.get("activo", True)
        self.ids: dict = g.get("ids", {})                    # entorno, agente, version, huella
        self.propuestas: list = g.get("propuestas", [])
        self.informes: list = g.get("informes", [])
        self.cuaderno: dict = g.get("cuaderno", {"lecciones": "", "hipotesis": "", "lecciones_utc": None})
        self.gasto: dict = g.get("gasto", {})                # "2026-12" -> USD
        self.marcas: dict = g.get("marcas", {})              # diario/repaso/extra -> día o semana; manual -> [utc]
        self.ultimo_error: Optional[str] = g.get("ultimo_error")
        self.n_id: int = g.get("n_id", 0)
        self.en_marcha: Optional[str] = None                 # tipo de la sesión en curso
        self.pedido: Optional[str] = None                    # «Analizar ahora» pendiente
        self._sesion: dict = {}                              # lo de la sesión en curso: propuestas, informe
        self._hilo: Optional[threading.Thread] = None

    # ── estado ────────────────────────────────────────────────────────────────

    def guardar(self) -> None:
        if not self.ruta:
            return
        with self.lock:
            config.escribir_json(self.ruta, {
                "activo": self.activo, "ids": self.ids, "propuestas": self.propuestas[-300:],
                "informes": self.informes[-60:], "cuaderno": self.cuaderno, "gasto": self.gasto,
                "marcas": self.marcas, "ultimo_error": self.ultimo_error, "n_id": self.n_id})

    def _id(self) -> int:
        self.n_id += 1
        return self.n_id

    def gasto_mes(self) -> float:
        return float(self.gasto.get(datetime.now(timezone.utc).strftime("%Y-%m"), 0.0))

    def _sumar_gasto(self, usd: float) -> None:
        mes = datetime.now(timezone.utc).strftime("%Y-%m")
        self.gasto[mes] = round(self.gasto.get(mes, 0.0) + usd, 4)

    # ── marcador ──────────────────────────────────────────────────────────────

    def seguir(self, precios: dict) -> None:
        """Puntúa cada propuesta con dirección a las 24 h y a los 7 días: movimiento a favor, en %."""
        ahora = _ahora_ms()
        with self.lock:
            for p in self.propuestas:
                px, ini = precios.get(p.get("simbolo") or ""), p.get("precio_inicio")
                if not p.get("sesgo") or not px or not ini:
                    continue
                mov = round(100 * p["sesgo"] * (px / ini - 1), 2)
                if p.get("a_24h") is None and ahora >= p["t"] + H24:
                    p["a_24h"] = mov
                if p.get("a_7d") is None and ahora >= p["t"] + D7:
                    p["a_7d"] = mov

    def marcador(self) -> dict:
        def uno(k):
            x = [p[k] for p in self.propuestas if p.get(k) is not None]
            return {"n": len(x), "a_favor_pct": round(100 * sum(v > 0 for v in x) / len(x)) if x else None,
                    "media_pct": round(sum(x) / len(x), 2) if x else None}
        aplicadas = [p for p in self.propuestas if p.get("estado") == "aplicada"]
        return {"a_24h": uno("a_24h"), "a_7d": uno("a_7d"), "propuestas": len(self.propuestas),
                "aplicadas": len(aplicadas)}

    # ── herramientas que ejecuta este proceso ─────────────────────────────────

    def ejecutar(self, nombre: str, entrada: dict) -> str:
        """Respuesta en texto para el agente. Un error se le devuelve como texto, para que corrija."""
        try:
            f = getattr(self, "_h_" + nombre, None)
            if f is None:
                return _json({"error": f"herramienta desconocida: {nombre}"})
            return _json(f(entrada or {}))
        except ValueError as e:
            return _json({"error": str(e)})
        except Exception as e:  # nunca tumbar la sesión por una herramienta
            log.exception("Herramienta %s", nombre)
            return _json({"error": f"fallo interno ({type(e).__name__})"})

    def _h_estrategia_jorge(self, _):
        try:
            with open(os.path.join(config.RAIZ, "README.md"), encoding="utf-8") as fh:
                texto = secciones_readme(fh.read())
        except OSError:
            texto = ""
        p = self.bot.p
        return {"documento": texto, "parametros_vigentes": {k: getattr(p, k) for k in config.AJUSTABLES},
                "nivel": config.nivel_de(p), "monedas": list(p.simbolos), "intervalo": p.intervalo}

    def _h_estado_jorge(self, _):
        i = self.bot.instantanea()
        mon = [{k: (_red(m[k], 4) if isinstance(m[k], float) else m[k]) for k in
                ("simbolo", "precio", "base", "cobertura", "neto", "base_objetivo", "neto_objetivo", "puntuacion", "vol")}
               for m in i["monedas"]]
        return {"utc": i["utc"], "patrimonio": _red(i["patrimonio"], 2), "capital_inicial": i["capital_inicial"],
                "ganancia_pct": _red(i["ganancia_pct"], 2), "mando": i["mando"], "vetos": i["vetos"],
                "exposicion_neta": _red(i["exposicion_neta"], 3), "exposicion_base": _red(i["exposicion_base"], 3),
                "financiacion_cobrada": _red(i["financiacion"], 2), "comisiones": _red(i["comisiones"], 2),
                "nivel": i["nivel"], "monedas": mon, "salud": i["salud"].get("estado")}

    def _h_estado_centinela(self, _):
        try:
            return puente_centinela.instantanea()
        except Exception as e:
            return {"error": f"no se pudo leer Centinela ({type(e).__name__})"}

    def _h_cuenta_manual(self, _):
        m = self.bot.asistente.instantanea(dict(self.bot.precios))["manual"]
        return {k: m[k] for k in ("capital_inicial", "patrimonio", "ganancia_pct", "posiciones", "operaciones", "acierto_pct")} \
            | {"ultimas_cerradas": m["cerradas"][:10]}

    def _h_velas(self, e):
        s, iv = str(e.get("simbolo", "")).upper(), e.get("intervalo", "4h")
        n = max(10, min(int(e.get("n") or 100), 200))
        fuente = self.bot.velas if iv == "4h" else self.bot.asistente.velas
        v = fuente.get(s)
        if v is None or not len(v):
            raise ValueError(f"no hay velas de {s} en {iv}; monedas: {', '.join(self.bot.p.simbolos)}")
        a = max(0, len(v) - n)
        return {"simbolo": s, "intervalo": iv, "filas": [
            [_utc(v.t[k]), *(float(f"{float(getattr(v, c)[k]):.6g}") for c in "ohlcv")] for k in range(a, len(v))]}

    def _h_avisos_recientes(self, e):
        horas = max(1, min(int(e.get("horas") or 24), 72))
        corte = _ahora_ms() - horas * 3600_000
        a = self.bot.asistente
        al = [{k: x.get(k) for k in ("utc", "simbolo", "patron", "lado", "precio", "fuerza", "a_4h", "a_24h")}
              for x in a.alertas if x["t"] >= corte]
        return {"avisos": al[-80:], "marcador_patrones": a.marcador, "lectura": a.lectura,
                "catalogo": {k: c.get("nombre") for k, c in patrones.CATALOGO.items()}}

    def _h_mi_historial(self, _):
        props = [{k: p.get(k) for k in ("id", "utc", "tipo", "simbolo", "sesgo", "horizonte_h", "confianza", "razon",
                                        "estado", "a_24h", "a_7d", "titulo")} for p in self.propuestas[-40:]]
        return {"marcador": self.marcador(), "propuestas": props, "cuaderno": self.cuaderno,
                "informes": [{"utc": x["utc"], "titular": x["titular"]} for x in self.informes[-10:]]}

    def _h_proponer(self, e):
        if len(self._sesion.get("propuestas", [])) >= MAX_PROPUESTAS:
            raise ValueError(f"ya hay {MAX_PROPUESTAS} propuestas en esta sesión")
        p = validar_propuesta(e, dict(self.bot.precios), self.bot.asistente.patrimonio(dict(self.bot.precios)),
                              tuple(self.bot.p.simbolos))
        with self.lock:
            p.update({"id": self._id(), "utc": _utc(), "t": _ahora_ms(), "estado": "nueva",
                      "sesion": self.en_marcha, "a_24h": None, "a_7d": None})
            self.propuestas.append(p)
            self._sesion.setdefault("propuestas", []).append(p["id"])
        self.guardar()
        log.info("Agente propone #%d: %s %s", p["id"], p["tipo"], p.get("simbolo") or p.get("titulo"))
        return {"ok": True, "id": p["id"]}

    def _h_guardar_cuaderno(self, e):
        out = {}
        with self.lock:
            if "hipotesis" in e:
                self.cuaderno["hipotesis"] = str(e["hipotesis"])[:3000]
                out["hipotesis"] = "guardadas"
            if "lecciones" in e:
                n = self.marcador()["a_24h"]["n"]
                if self.en_marcha != "repaso":
                    raise ValueError("las lecciones solo se reescriben en el repaso semanal")
                if n < MIN_LECCIONES:
                    raise ValueError(f"solo hay {n} propuestas puntuadas; hacen falta {MIN_LECCIONES} para cambiar lecciones")
                self.cuaderno["lecciones"] = str(e["lecciones"])[:3000]
                self.cuaderno["lecciones_utc"] = _utc()
                out["lecciones"] = "guardadas"
        self.guardar()
        return out or {"error": "no mandaste nada que guardar"}

    def _h_publicar_informe(self, e):
        titular, texto = str(e.get("titular", "")).strip()[:160], str(e.get("texto", "")).strip()[:4000]
        if not titular or not texto:
            raise ValueError("faltan titular o texto")
        inf = {"utc": _utc(), "tipo": self.en_marcha, "titular": titular, "texto": texto,
               "propuestas": list(self._sesion.get("propuestas", []))}
        with self.lock:
            self.informes.append(inf)
            self._sesion["informe"] = inf
        self.guardar()
        return {"ok": True}

    # ── lo que pulsa el dueño ─────────────────────────────────────────────────

    def aplicar(self, id_: int) -> dict:
        with self.lock:
            p = next((x for x in self.propuestas if x["id"] == id_), None)
        if p is None:
            raise ValueError("propuesta desconocida")
        if p["estado"] != "nueva":
            raise ValueError(f"esa propuesta ya está {p['estado']}")
        if p["tipo"] == "idea":
            raise ValueError("una idea no se aplica: se diseña y se prueba antes")
        if _ahora_ms() - p["t"] > CADUCA_H[p["tipo"]] * 3600_000:
            raise ValueError("la propuesta ha caducado: el mercado ya no es el de entonces")
        b = self.bot
        if p["tipo"] == "veto":
            r = b.poner_veto(p["simbolo"], p["modo"], p["horas"])
        else:
            with b.lock:
                precios = dict(b.precios)
                if p["tipo"] == "operacion":
                    r = b.asistente.abrir(p["simbolo"], p["lado"], p["usdt"], precios, p["stop"], p.get("objetivo"),
                                          nota=f"Agente #{p['id']}")
                else:
                    r = b.asistente.poner_nivel(p["simbolo"], p["precio"], precios, p.get("nota") or f"Agente #{p['id']}")
        with self.lock:
            p["estado"], p["aplicada_utc"] = "aplicada", _utc()
        self.guardar()
        return {"ok": True, "propuesta": p, "resultado": r}

    def descartar(self, id_: int) -> dict:
        with self.lock:
            p = next((x for x in self.propuestas if x["id"] == id_), None)
            if p is None:
                raise ValueError("propuesta desconocida")
            if p["estado"] == "nueva":
                p["estado"] = "descartada"
        self.guardar()
        return {"ok": True}

    def poner_activo(self, activo: bool) -> dict:
        self.activo = bool(activo)
        self.guardar()
        return self.instantanea()

    def pedir_analisis(self) -> dict:
        hoy = datetime.now(timezone.utc).date().isoformat()
        with self.lock:
            hechos = [u for u in self.marcas.get("manual", []) if u.startswith(hoy)]
            if len(hechos) >= MANUALES_AL_DIA:
                raise ValueError(f"ya van {MANUALES_AL_DIA} análisis a mano hoy")
            if self.en_marcha or self.pedido:
                raise ValueError("ya hay un análisis en marcha")
            if self.gasto_mes() >= TOPE_MES_USD:
                raise ValueError(f"se llegó al tope de gasto del mes ({TOPE_MES_USD:g} $)")
            self.pedido = "manual"
            self.marcas["manual"] = hechos + [_utc()]
        self.guardar()
        return self.instantanea()

    def instantanea(self) -> dict:
        with self.lock:
            ahora = _ahora_ms()
            props = []
            for p in reversed(self.propuestas[-60:]):
                q = dict(p)
                q["aplicable"] = (p["estado"] == "nueva" and p["tipo"] != "idea"
                                  and ahora - p["t"] <= CADUCA_H[p["tipo"]] * 3600_000)
                props.append(q)
            clave = getattr(self.bot, "claude", None)
            return {"activo": self.activo, "conectado": bool(clave and clave.configurada),
                    "en_marcha": self.en_marcha or self.pedido, "propuestas": props,
                    "informes": list(reversed(self.informes[-20:])), "cuaderno": self.cuaderno,
                    "marcador": self.marcador(), "gasto_mes": round(self.gasto_mes(), 2), "tope_mes": TOPE_MES_USD,
                    "ultimo_error": self.ultimo_error, "hora_diario_utc": HORA_DIARIO_UTC,
                    "manuales_hoy": sum(1 for u in self.marcas.get("manual", [])
                                        if u.startswith(datetime.now(timezone.utc).date().isoformat())),
                    "manuales_max": MANUALES_AL_DIA, "sitios": SITIOS}

    # ── cuándo toca ───────────────────────────────────────────────────────────

    def toca(self, ahora: Optional[datetime] = None) -> Optional[str]:
        """Qué sesión toca ahora (o None). No abre nada: solo decide."""
        ahora = ahora or datetime.now(timezone.utc)
        clave = getattr(self.bot, "claude", None)
        if self.en_marcha or not clave or not clave.configurada:
            return None
        if self.pedido:
            return self.pedido
        if not self.activo or self.gasto_mes() >= TOPE_MES_USD:
            return None
        dia, semana = ahora.date().isoformat(), ahora.strftime("%G-W%V")
        if ahora.weekday() == DIA_REPASO and ahora.hour >= HORA_REPASO_UTC and self.marcas.get("repaso") != semana:
            return "repaso"
        if ahora.hour >= HORA_DIARIO_UTC and self.marcas.get("diario") != dia:
            return "diario"
        ultima = self.marcas.get("extra_ms", 0)
        if _ahora_ms() - ultima >= H24 and self._tiron() is not None:
            return "extra"
        return None

    def _tiron(self) -> Optional[float]:
        v = self.bot.asistente.velas.get("BTCUSDT")
        if v is None or len(v) < 9:
            return None
        mov = 100 * (float(v.c[-1]) / float(v.c[-9]) - 1)
        return round(mov, 2) if abs(mov) >= TIRON_PCT else None

    def vigilar(self) -> None:
        """Lo llama el ciclo del bot cada minuto: si toca, lanza la sesión en un hilo aparte."""
        tipo = self.toca()
        if tipo is None:
            return
        ahora = datetime.now(timezone.utc)
        with self.lock:
            self.en_marcha, self.pedido = tipo, None
            if tipo == "diario":
                self.marcas["diario"] = ahora.date().isoformat()
            elif tipo == "repaso":
                self.marcas["repaso"] = ahora.strftime("%G-W%V")
            elif tipo == "extra":
                self.marcas["extra_ms"] = _ahora_ms()
        self.guardar()
        self._hilo = threading.Thread(target=self._correr, args=(tipo,), name=f"agente-{tipo}", daemon=True)
        self._hilo.start()

    # ── la sesión con Claude ──────────────────────────────────────────────────

    def _correr(self, tipo: str) -> None:
        coste = 0.0
        self._sesion = {}
        try:
            coste = self.sesion(tipo)
            self.ultimo_error = None
        except Exception as e:
            log.exception("La sesión del agente falló")
            self.ultimo_error = f"{_utc()}: {type(e).__name__}"
        finally:
            with self.lock:
                self._sumar_gasto(coste)
                self.en_marcha = None
            self.guardar()
        inf = self._sesion.get("informe")
        if inf:
            self._avisar(inf)

    def _avisar(self, inf: dict) -> None:
        try:
            import html
            props = [p for p in self.propuestas if p["id"] in inf["propuestas"]]
            lineas = [f"🧠 <b>{html.escape(inf['titular'])}</b>", "", html.escape(inf["texto"][:2500])]
            if props:
                lineas += ["", f"<b>{len(props)} propuesta(s)</b> — se aplican desde el panel (Asistente → Agente):"]
                lineas += [f"• {html.escape(texto_propuesta(p))}" for p in props]
            self.bot._fuera("\n".join(lineas), "agente")
        except Exception:
            log.exception("No se pudo avisar del informe del agente")

    def cliente(self):
        clave = self.bot.claude.clave
        if self._cliente:
            return self._cliente(clave)
        import anthropic
        return anthropic.Anthropic(api_key=clave, max_retries=2, timeout=120)

    def preparar(self, c) -> dict:
        """Crea (una vez) o actualiza el entorno y el agente cuando cambia su configuración."""
        h = huella_config()
        ids = dict(self.ids)
        if not ids.get("entorno"):
            ids["entorno"] = c.beta.environments.create(name="jorge-analista", config=entorno_config()).id
        elif ids.get("huella") != h:
            c.beta.environments.update(ids["entorno"], config=entorno_config())
        if not ids.get("agente"):
            a = c.beta.agents.create(name=NOMBRE, model=MODELO, system=SISTEMA, tools=herramientas_agente(),
                                     description="Estudia la estrategia de Jorge y el mercado; propone, no opera.")
            ids["agente"], ids["version"] = a.id, a.version
        elif ids.get("huella") != h:
            a = c.beta.agents.update(ids["agente"], name=NOMBRE, model=MODELO, system=SISTEMA, tools=herramientas_agente())
            ids["version"] = a.version
        ids["huella"] = h
        with self.lock:
            self.ids = ids
        self.guardar()
        return ids

    def arranque(self, tipo: str) -> str:
        ahora = _utc()
        base = f"Hora: {ahora} (UTC). Sesión: {tipo}.\n"
        if tipo == "repaso":
            return base + ("Repaso semanal. Lee mi_historial: mira qué propuestas acertaron y cuáles no, en qué tipo de "
                           "mercado, y si tu forma de proponer tiene un sesgo. Reescribe tus hipótesis. Si hay al menos "
                           f"{MIN_LECCIONES} propuestas puntuadas, puedes reescribir tus lecciones. Repasa las ideas de mejora "
                           "de reglas y deja como mucho una idea nueva si de verdad la ves. Termina con publicar_informe: "
                           "qué aprendiste esta semana, en pocas líneas.")
        extra = ""
        if tipo == "extra":
            extra = f"Motivo: Bitcoin se ha movido un {self._tiron() or 0:+.1f} % en 4 horas. Mira qué lo explica.\n"
        if tipo == "manual":
            extra = "El dueño ha pedido un análisis ahora.\n"
        return base + extra + ("Empieza por mi_historial y estrategia_jorge (si no la conoces), luego estado_jorge, "
                               "estado_centinela, cuenta_manual y avisos_recientes. Después busca en la web lo que mueve el "
                               "mercado hoy. Propón solo lo que tenga motivo claro (o nada). Apunta hipótesis si aprendiste "
                               "algo. Termina con publicar_informe.")

    def sesion(self, tipo: str) -> float:
        """Una sesión completa. Devuelve lo que costó en USD (precio de lista)."""
        c = self.cliente()
        ids = self.preparar(c)
        s = c.beta.sessions.create(
            agent={"type": "agent", "id": ids["agente"], "version": ids["version"]},
            environment_id=ids["entorno"], title=f"Jorge · {tipo} · {_utc()[:16]}",
            budget={"type": "limit", "max_list_cost": {"amount": str(PRESUPUESTO_CENT[tipo]), "currency": "USD"}})
        log.info("Agente: sesión %s (%s)", s.id, tipo)
        limite = time.monotonic() + MAX_MINUTOS * 60
        vistos: set = set()
        interrumpida = False
        primera = True
        for _ in range(5):                       # reconexiones del flujo, como mucho
            try:
                with c.beta.sessions.events.stream(session_id=s.id) as flujo:
                    if primera:
                        c.beta.sessions.events.send(session_id=s.id, events=[
                            {"type": "user.message", "content": [{"type": "text", "text": self.arranque(tipo)}]}])
                        primera = False
                    else:                         # lo que pasó mientras estábamos fuera
                        for ev in c.beta.sessions.events.list(session_id=s.id):
                            if ev.id not in vistos:
                                vistos.add(ev.id)
                                self._evento(c, s.id, ev)
                    for ev in flujo:
                        if ev.id not in vistos:
                            vistos.add(ev.id)
                            self._evento(c, s.id, ev)
                        if ev.type == "session.status_terminated":
                            raise StopIteration
                        if ev.type == "session.status_idle" and ev.stop_reason.type != "requires_action":
                            if ev.stop_reason.type != "end_turn":
                                log.warning("Agente: la sesión paró (%s)", ev.stop_reason.type)
                            raise StopIteration
                        if not interrumpida and time.monotonic() > limite:
                            interrumpida = True
                            log.warning("Agente: la sesión pasa de %d min; se interrumpe", MAX_MINUTOS)
                            c.beta.sessions.events.send(session_id=s.id, events=[{"type": "user.interrupt"}])
                        elif interrumpida and time.monotonic() > limite + 180:
                            raise StopIteration
                break
            except StopIteration:
                break
            except Exception as e:
                if time.monotonic() > limite + 180:
                    raise
                log.warning("Agente: se cortó el flujo (%s); reconecto", type(e).__name__)
                time.sleep(5)
        try:
            u = c.beta.sessions.retrieve(session_id=s.id).usage
            coste = int(u.list_cost.amount) / 100 if u and u.list_cost else PRESUPUESTO_CENT[tipo] / 100
        except Exception:
            coste = PRESUPUESTO_CENT[tipo] / 100     # sin dato: se cuenta el tope, por prudencia
        log.info("Agente: sesión %s terminada, %.2f $", s.id, coste)
        return coste

    def _evento(self, c, sesion_id: str, ev) -> None:
        if ev.type == "agent.custom_tool_use":
            texto = self.ejecutar(ev.name, ev.input)
            c.beta.sessions.events.send(session_id=sesion_id, events=[{
                "type": "user.custom_tool_result", "custom_tool_use_id": ev.id,
                "content": [{"type": "text", "text": texto}]}])
        elif ev.type in ("agent.tool_use", "agent.mcp_tool_use") and getattr(ev, "evaluated_permission", None) == "ask":
            c.beta.sessions.events.send(session_id=sesion_id, events=[{
                "type": "user.tool_confirmation", "tool_use_id": ev.id, "result": "deny",
                "deny_message": "Esa herramienta no está permitida."}])
        elif ev.type == "session.error":
            log.warning("Agente: error de sesión (%s)", getattr(getattr(ev, "error", None), "type", "?"))


def validar_propuesta(e: dict, precios: dict, patrimonio_manual: float, simbolos: tuple) -> dict:
    """Los límites del agente, en código: lo que no cumple vuelve como error y no se guarda."""
    tipo = e.get("tipo")
    if tipo not in TIPOS:
        raise ValueError(f"tipo desconocido; usa {', '.join(TIPOS)}")
    razon = str(e.get("razon") or "").strip()
    if len(razon) < 10:
        raise ValueError("falta la razón")
    fuentes = [str(u)[:300] for u in (e.get("fuentes") or []) if str(u).startswith("http")][:5]
    p = {"tipo": tipo, "razon": razon[:800], "fuentes": fuentes,
         "confianza": e.get("confianza") if e.get("confianza") in ("baja", "media", "alta") else "media"}
    if tipo == "idea":
        for k in ("titulo", "hipotesis", "como_medirla"):
            if not str(e.get(k) or "").strip():
                raise ValueError(f"a una idea le falta '{k}'")
        p.update({k: str(e[k]).strip()[:800] for k in ("titulo", "hipotesis", "como_medirla")})
        return p
    s = str(e.get("simbolo") or "").upper().replace("/", "").replace(":USDT", "")
    if s not in simbolos:
        raise ValueError(f"moneda desconocida; las de Jorge son {', '.join(simbolos)}")
    px = precios.get(s)
    if not px:
        raise ValueError("no hay precio de esa moneda ahora mismo")
    sesgo = e.get("sesgo")
    p.update({"simbolo": s, "precio_inicio": px, "sesgo": sesgo if sesgo in (-1, 0, 1) else 0,
              "horizonte_h": max(4, min(int(e.get("horizonte_h") or 24), 168))})
    if tipo == "veto":
        if e.get("modo") not in VETOS:
            raise ValueError("el veto es congelar, cubrir o cerrar")
        horas = float(e.get("horas") or 0)
        if not 1 <= horas <= MAX_VETO_H:
            raise ValueError(f"un veto dura de 1 a {MAX_VETO_H} horas")
        p.update({"modo": e["modo"], "horas": horas})
    elif tipo == "operacion":
        lado = e.get("lado")
        if lado not in (1, -1):
            raise ValueError("lado: 1 largo o -1 corto")
        try:
            usdt, stop = float(e.get("usdt")), float(e.get("stop"))
        except (TypeError, ValueError):
            raise ValueError("una operación necesita usdt y stop (números)")
        tope = MAX_OPERACION_PCT * max(patrimonio_manual, 0)
        if not 5 <= usdt <= tope:
            raise ValueError(f"el importe va de 5 a {tope:.0f} USDT (10 % de la cuenta manual)")
        if not lado * (px - stop) > 0:
            raise ValueError("el stop tiene que quedar al otro lado del precio")
        if abs(px - stop) / px > MAX_STOP_PCT:
            raise ValueError(f"el stop no puede estar a más de un {MAX_STOP_PCT * 100:.0f} % del precio")
        obj = e.get("objetivo")
        if obj is not None:
            obj = float(obj)
            if not lado * (obj - px) > 0:
                raise ValueError("el objetivo tiene que quedar a favor del precio")
        p.update({"lado": lado, "usdt": round(usdt, 2), "stop": stop, "objetivo": obj, "sesgo": lado})
    elif tipo == "vigilar":
        try:
            precio = float(e.get("precio"))
        except (TypeError, ValueError):
            raise ValueError("falta el precio a vigilar")
        if not precio > 0 or precio == px:
            raise ValueError("pon un precio distinto del actual")
        p.update({"precio": precio, "nota": str(e.get("nota") or "")[:120]})
    return p


def texto_propuesta(p: dict) -> str:
    m = (p.get("simbolo") or "").replace("USDT", "")
    if p["tipo"] == "veto":
        que = {"congelar": "que el bot no toque", "cubrir": "cubrir del todo", "cerrar": "salir de"}[p["modo"]]
        return f"{que} {m} durante {p['horas']:g} h"
    if p["tipo"] == "operacion":
        return f"{'largo' if p['lado'] == 1 else 'corto'} en {m} con {p['usdt']:g} USDT, stop {p['stop']:g}"
    if p["tipo"] == "vigilar":
        return f"avisar si {m} cruza {p['precio']:g}"
    return f"idea: {p.get('titulo', '')}"
