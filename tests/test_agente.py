"""El agente: límites en código, aplicar solo con el dueño, marcador, cuaderno, cuándo toca y una sesión
completa contra un Claude de mentira (sin red, sin gastar)."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace as NS

import pytest

from bot import agente as ag
from bot import claude as cl
from tests.test_ejecutor import SIMBOLOS, avanzar, bot  # noqa: F401  (fixture)

S = SIMBOLOS[0]


@pytest.fixture
def ab(bot, tmp_path):  # noqa: F811
    avanzar(bot, 0)
    bot.asistente.simbolos = tuple(SIMBOLOS)   # en vivo lo pone el ciclo
    bot.decidir()
    bot.claude = cl.ClaveClaude(None, comprobar=lambda c: "ok")
    bot.claude.clave = "sk-ant-prueba"
    bot.agente = ag.Agente(bot, str(tmp_path / "estado_agente.json"))
    return bot


def propuesta(a, **kw):
    r = json.loads(a.ejecutar("proponer", kw))
    assert "error" not in r, r
    return r["id"]


def test_operacion_con_limites(ab):
    a, px = ab.agente, ab.precios[S]
    base = {"tipo": "operacion", "simbolo": S, "lado": 1, "razon": "rompe la resistencia con volumen"}
    err = lambda **kw: json.loads(a.ejecutar("proponer", {**base, **kw})).get("error", "")  # noqa: E731
    assert "stop" in err(usdt=50)                                     # sin stop no hay operación
    assert "10 %" in err(usdt=500, stop=px * 0.97)                    # más del 10 % de 1 000 USDT
    assert "otro lado" in err(usdt=50, stop=px * 1.01)
    assert "8 %" in err(usdt=50, stop=px * 0.80)
    assert "moneda" in json.loads(a.ejecutar("proponer", {**base, "simbolo": "ZZZUSDT", "usdt": 50, "stop": 1}))["error"]
    i = propuesta(a, **base, usdt=50, stop=px * 0.97, sesgo=1, fuentes=["https://coinglass.com/x", "nada"])
    p = a.propuestas[-1]
    assert p["id"] == i and p["estado"] == "nueva" and p["fuentes"] == ["https://coinglass.com/x"]
    assert not ab.asistente.manual["posiciones"], "proponer no opera"


def test_veto_y_maximo_por_sesion(ab):
    a = ab.agente
    assert "72" in json.loads(a.ejecutar("proponer", {"tipo": "veto", "simbolo": S, "modo": "cerrar", "horas": 200,
                                                       "razon": "liquidaciones de largos por debajo"}))["error"]
    for _ in range(ag.MAX_PROPUESTAS):
        propuesta(a, tipo="vigilar", simbolo=S, precio=ab.precios[S] * 1.1, razon="resistencia semanal")
    assert "ya hay" in json.loads(a.ejecutar("proponer", {"tipo": "idea", "titulo": "t", "hipotesis": "h",
                                                           "como_medirla": "c", "razon": "una idea más"}))["error"]


def test_aplicar_solo_por_el_dueno_y_una_vez(ab):
    a = ab.agente
    i = propuesta(a, tipo="veto", simbolo=S, modo="congelar", horas=6, razon="noticia regulatoria pendiente")
    assert S not in ab.asistente.vetos_activos()
    a.aplicar(i)
    assert ab.asistente.vetos_activos()[S]["modo"] == "congelar"
    with pytest.raises(ValueError, match="aplicada"):
        a.aplicar(i)
    j = propuesta(a, tipo="operacion", simbolo=S, lado=-1, usdt=40, stop=ab.precios[S] * 1.03, razon="rechazo en la resistencia")
    a.aplicar(j)
    pos = ab.asistente.manual["posiciones"][-1]
    assert pos["lado"] == -1 and pos["nota"] == f"Agente #{j}"
    k = propuesta(a, tipo="idea", titulo="Salir antes del fin de semana", hipotesis="h", como_medirla="c",
                  razon="los fines de semana hay menos liquidez")
    with pytest.raises(ValueError, match="idea"):
        a.aplicar(k)


def test_caduca(ab):
    a = ab.agente
    i = propuesta(a, tipo="operacion", simbolo=S, lado=1, usdt=40, stop=ab.precios[S] * 0.97, razon="rebote en soporte")
    a.propuestas[-1]["t"] -= 5 * 3600_000
    with pytest.raises(ValueError, match="caducado"):
        a.aplicar(i)
    assert not a.instantanea()["propuestas"][0]["aplicable"]


def test_marcador_a_24h_y_7d(ab):
    a = ab.agente
    propuesta(a, tipo="vigilar", simbolo=S, precio=ab.precios[S] * 1.1, sesgo=1, razon="tendencia alcista limpia")
    p = a.propuestas[-1]
    p["t"] -= 8 * 24 * 3600_000
    a.seguir({S: p["precio_inicio"] * 1.02})
    assert p["a_24h"] == 2.0 and p["a_7d"] == 2.0
    m = a.marcador()
    assert m["a_24h"] == {"n": 1, "a_favor_pct": 100, "media_pct": 2.0}


def test_lecciones_solo_en_el_repaso_y_con_datos(ab):
    a = ab.agente
    assert json.loads(a.ejecutar("guardar_cuaderno", {"hipotesis": "los barridos fallan en fin de semana"})) == {"hipotesis": "guardadas"}
    assert "repaso" in json.loads(a.ejecutar("guardar_cuaderno", {"lecciones": "x"}))["error"]
    a.en_marcha = "repaso"
    assert "30" in json.loads(a.ejecutar("guardar_cuaderno", {"lecciones": "x"}))["error"]
    a.propuestas += [{"id": 900 + k, "a_24h": 1.0, "tipo": "vigilar", "estado": "nueva", "t": 0} for k in range(30)]
    assert json.loads(a.ejecutar("guardar_cuaderno", {"lecciones": "aprendido"})) == {"lecciones": "guardadas"}
    assert a.cuaderno["lecciones"] == "aprendido"


def test_cuando_toca(ab):
    a = ab.agente
    lunes_10 = datetime(2026, 12, 7, 10, tzinfo=timezone.utc)
    lunes_14 = datetime(2026, 12, 7, 14, tzinfo=timezone.utc)
    domingo_16 = datetime(2026, 12, 6, 16, tzinfo=timezone.utc)
    assert a.toca(lunes_10) is None
    assert a.toca(lunes_14) == "diario"
    assert a.toca(domingo_16) == "repaso"
    a.marcas["diario"] = "2026-12-07"
    assert a.toca(lunes_14) is None
    a.gasto[datetime.now(timezone.utc).strftime("%Y-%m")] = ag.TOPE_MES_USD
    a.marcas.pop("diario")
    assert a.toca(lunes_14) is None, "con el tope del mes no arranca"
    a.activo = True
    ab.claude.clave = ""
    assert a.toca(lunes_14) is None, "sin clave no arranca"


def test_pedir_analisis_tiene_tope(ab):
    a = ab.agente
    for _ in range(ag.MANUALES_AL_DIA):
        a.pedir_analisis()
        a.pedido = None
    with pytest.raises(ValueError, match="ya van"):
        a.pedir_analisis()


def test_herramientas_de_lectura_no_fallan(ab):
    a = ab.agente
    for nombre, e in [("estrategia_jorge", {}), ("estado_jorge", {}), ("estado_centinela", {}), ("cuenta_manual", {}),
                      ("velas", {"simbolo": S, "intervalo": "4h", "n": 20}), ("avisos_recientes", {"horas": 12}),
                      ("mi_historial", {})]:
        r = json.loads(a.ejecutar(nombre, e))
        assert "error" not in r or nombre == "estado_centinela", (nombre, r)
    assert len(json.loads(a.ejecutar("velas", {"simbolo": S, "intervalo": "4h", "n": 20}))["filas"]) == 20
    assert "error" in json.loads(a.ejecutar("velas", {"simbolo": "ZZZ", "intervalo": "4h"}))
    assert "error" in json.loads(a.ejecutar("no_existe", {}))


def test_solo_web_de_la_lista_y_nada_del_contenedor():
    t = ag.herramientas_agente()[0]
    conf = {c["name"]: c for c in t["configs"]}
    assert t["default_config"]["enabled"] is False
    assert all(not conf[n]["enabled"] for n in ("bash", "read", "write", "edit", "glob", "grep"))
    assert conf["web_search"]["allowed_domains"] == ag.SITIOS and len(ag.SITIOS) <= 64
    assert ag.entorno_config()["networking"]["type"] == "limited"


# ── una sesión entera contra un Claude de mentira ──────────────────────────────

def ev(tipo, **kw):
    return NS(type=tipo, id=kw.pop("id", f"sevt_{tipo}_{id(kw)}"), **kw)


class Flujo:
    def __init__(self, eventos):
        self.eventos = eventos

    def __enter__(self):
        return iter(self.eventos)

    def __exit__(self, *a):
        return False


class ClaudeFalso:
    def __init__(self, guion):
        self.enviados, self.creados = [], []
        self.guion = guion
        b = NS()
        b.environments = NS(create=lambda **k: self._crea("entorno", k, NS(id="env_1")), update=lambda *a, **k: None)
        b.agents = NS(create=lambda **k: self._crea("agente", k, NS(id="agent_1", version=1)),
                      update=lambda *a, **k: NS(version=2))
        b.sessions = NS(create=lambda **k: self._crea("sesion", k, NS(id="sesn_1")),
                        retrieve=lambda **k: NS(usage=NS(list_cost=NS(amount="37", currency="USD"))),
                        events=NS(stream=lambda **k: Flujo(self.guion), send=self._envia, list=lambda **k: []))
        self.beta = b

    def _crea(self, que, k, r):
        self.creados.append((que, k))
        return r

    def _envia(self, session_id, events):
        self.enviados += events


def test_sesion_completa(ab):
    px = ab.precios[S]
    guion = [
        ev("agent.custom_tool_use", id="sevt_1", name="estado_jorge", input={}),
        ev("agent.custom_tool_use", id="sevt_2", name="proponer",
           input={"tipo": "veto", "simbolo": S, "modo": "cubrir", "horas": 12, "sesgo": -1,
                  "razon": "muchos largos apalancados por debajo", "fuentes": ["https://coinglass.com/liq"]}),
        ev("agent.tool_use", id="sevt_3", name="bash", evaluated_permission="ask"),
        ev("agent.custom_tool_use", id="sevt_4", name="publicar_informe",
           input={"titular": "Mercado nervioso", "texto": "Hay muchas liquidaciones cerca."}),
        ev("session.status_idle", stop_reason=NS(type="end_turn")),
    ]
    falso = ClaudeFalso(guion)
    a = ab.agente
    a._cliente = lambda clave: falso
    enviados_tg = []
    ab._fuera = lambda texto, tipo=None, **kw: enviados_tg.append((texto, tipo))
    a.pedir_analisis()
    a.vigilar()
    a._hilo.join(5)
    assert not a._hilo.is_alive() and a.en_marcha is None and a.ultimo_error is None
    # el agente y su entorno se crean una vez, con su presupuesto por sesión
    sesion = [k for q, k in falso.creados if q == "sesion"][0]
    assert sesion["budget"]["max_list_cost"] == {"amount": "100", "currency": "USD"}
    assert a.ids == {"entorno": "env_1", "agente": "agent_1", "version": 1, "huella": ag.huella_config()}
    # cada herramienta tuvo su respuesta; la del contenedor, denegada
    resultados = {e["custom_tool_use_id"]: e for e in falso.enviados if e["type"] == "user.custom_tool_result"}
    assert set(resultados) == {"sevt_1", "sevt_2", "sevt_4"}
    assert any(e["type"] == "user.tool_confirmation" and e["result"] == "deny" for e in falso.enviados)
    # propuesta guardada, informe publicado, gasto apuntado, aviso fuera
    assert a.propuestas[-1]["modo"] == "cubrir" and a.propuestas[-1]["precio_inicio"] == px
    assert a.informes[-1]["titular"] == "Mercado nervioso" and a.informes[-1]["propuestas"] == [a.propuestas[-1]["id"]]
    assert a.gasto_mes() == 0.37
    assert enviados_tg and "Mercado nervioso" in enviados_tg[0][0] and enviados_tg[0][1] == "agente"
    # la segunda vez no vuelve a crear el agente
    falso.creados.clear()
    falso.guion[:] = [ev("session.status_idle", stop_reason=NS(type="end_turn"))]
    a.pedir_analisis()
    a.vigilar()
    a._hilo.join(5)
    assert [q for q, _ in falso.creados] == ["sesion"]


def test_el_panel_del_agente(ab):
    from fastapi.testclient import TestClient

    from bot import panel
    from tests.test_panel import AUT, TOKEN
    c = TestClient(panel.construir_app(ab, TOKEN))
    assert c.get("/api/agente").status_code == 401
    i = propuesta(ab.agente, tipo="vigilar", simbolo=S, precio=ab.precios[S] * 1.05, razon="techo del rango de la semana")
    r = c.get("/api/agente", headers=AUT).json()
    assert r["conectado"] and r["propuestas"][0]["id"] == i and r["propuestas"][0]["aplicable"]
    assert c.post("/api/agente/aplicar", json={"id": i}, headers=AUT).status_code == 200
    assert c.post("/api/agente/aplicar", json={"id": i}, headers=AUT).status_code == 400
    assert c.post("/api/agente/activo", json={"activo": False}, headers=AUT).json()["activo"] is False
    assert c.post("/api/agente/activo", json={"activo": "no"}, headers=AUT).status_code == 400
    assert c.post("/api/agente/otra", json={}, headers=AUT).status_code == 404
