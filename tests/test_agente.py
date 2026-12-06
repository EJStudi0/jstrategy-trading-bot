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


def test_abre_solo_webs_de_la_lista_y_nada_del_contenedor():
    t = ag.herramientas_agente()[0]
    conf = {c["name"]: c for c in t["configs"]}
    assert t["default_config"]["enabled"] is False
    assert all(not conf[n]["enabled"] for n in ("bash", "read", "write", "edit", "glob", "grep"))
    assert conf["web_fetch"]["allowed_domains"] == ag.SITIOS and len(ag.SITIOS) <= 64
    assert "allowed_domains" not in conf["web_search"]          # buscar sí, de cualquier tema (charla libre)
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


# ── laboratorio ──────────────────────────────────────────────────────────────

from investigacion import laboratorio_agente as la  # noqa: E402


def test_cambios_validos_y_no_validos():
    assert la.validar_cambios({"banda_cobertura": "0.15", "filtro_ancla": False}) == {"banda_cobertura": 0.15, "filtro_ancla": False}
    assert la.validar_cambios({"simbolos": ["ethusdt", "BTCUSDT"]}) == {"simbolos": ("BTCUSDT", "ETHUSDT")}
    assert la.validar_cambios({"cruces": [[5, 20], [2, 8], [5, 20]]}) == {"cruces": ((2, 8), (5, 20))}
    for malo, texto in [({"vol_cartera": 0.9}, "va de"), ({"zzz": 1}, "no se puede"), ({}, "faltan"),
                        ({"simbolos": ["ETHUSDT", "SOLUSDT"]}, "BTCUSDT"), ({"cruces": [[8, 2]]}, "cruces"),
                        ({"filtro_ancla": "no"}, "sí o no"), ({"vol_cartera": float("nan")}, "va de"),
                        ({k: 0.2 for k in ("vol_cartera", "tope_base", "banda_base", "vol_minima", "banda_sin_base")}, "4")]:
        with pytest.raises(ValueError, match=texto):
            la.validar_cambios(malo)


def _res(sharpe, dd, meses, anios):
    return {"metricas": {"sharpe": sharpe, "max_dd_pct": dd, "meses_positivos_pct": meses, "cagr_pct": 1.0},
            "por_anio": dict(zip(("2020", "2021", "2022", "2023"), anios))}


def test_regla_de_mejora():
    base = _res(2.0, -10, 60, [10, 10, 10, 10])
    assert la.veredicto(base, _res(2.1, -12, 57, [11, 11, 11, 9]))["mejora"]
    assert not la.veredicto(base, _res(2.09, -10, 60, [11] * 4))["mejora"]            # poco Sharpe
    assert not la.veredicto(base, _res(2.5, -12.1, 60, [11] * 4))["mejora"]           # caída más honda
    assert not la.veredicto(base, _res(2.5, -10, 56, [11] * 4))["mejora"]             # menos meses buenos
    v = la.veredicto(base, _res(2.5, -10, 60, [11, 11, 9, 9]))                         # 2 de 4 no es mayoría
    assert not v["mejora"] and "2 de 4" in v["fallos"][0]


def resultado_lab(mejora):
    b, v = _res(2.0, -10, 60, [10] * 4), _res(2.3 if mejora else 1.9, -10, 60, [11 if mejora else 9] * 4)
    return {"tramo": "diseño", "ahora": b, "variante": v, "veredicto": la.veredicto(b, v)}


def test_probar_idea_y_gastar_la_prueba_una_vez(ab):
    a = ab.agente
    llamadas = []
    a._medir = lambda aj, ca, tramo: llamadas.append(tramo) or resultado_lab(mejora=ca.get("banda_base") != 0.5)
    r = json.loads(a.ejecutar("probar_idea", {"titulo": "Base más quieta", "hipotesis": "menos comisiones al mover menos",
                                              "cambios": {"banda_base": 0.6}}))
    assert r["veredicto"]["mejora"] and llamadas == ["diseño"]
    malo = json.loads(a.ejecutar("probar_idea", {"titulo": "t", "hipotesis": "una hipótesis", "cambios": {"banda_base": 0.5}}))
    assert not malo["veredicto"]["mejora"]
    with pytest.raises(ValueError, match="no mejora"):
        a.gastar_prueba(malo["id"])
    a.gastar_prueba(r["id"])
    assert llamadas == ["diseño", "diseño", "prueba"]
    with pytest.raises(ValueError, match="ya gastó"):
        a.gastar_prueba(r["id"])
    i = a.instantanea()
    assert i["lab_medidas"] == 2 and i["lab_pruebas"] == 1
    v = next(x for x in i["laboratorio"] if x["id"] == r["id"])
    assert not v["puede_probar"] and "programarlo" in v["motivo_no_aplicar"]     # banda_base no es del panel
    hist = json.loads(a.ejecutar("mi_historial", {}))["laboratorio"]
    assert hist["medidas"] == 2 and hist["ultimas"][0]["diseño"]["mejora"]


def test_tope_de_mediciones_por_sesion(ab):
    a = ab.agente
    a._medir = lambda *x: resultado_lab(False)
    for _ in range(ag.MAX_PRUEBAS_SESION):
        assert "id" in json.loads(a.ejecutar("probar_idea", {"titulo": "t", "hipotesis": "una hipótesis", "cambios": {"dias_vol": 20}}))
    assert "ya mediste" in json.loads(a.ejecutar("probar_idea", {"titulo": "t", "hipotesis": "h" * 20, "cambios": {"dias_vol": 20}}))["error"]


def test_aplicar_variante_solo_si_pasa_la_prueba_y_nada_cambio(ab):
    a = ab.agente
    a._medir = lambda *x: resultado_lab(True)
    r = json.loads(a.ejecutar("probar_idea", {"titulo": "Algo menos de riesgo", "hipotesis": "menos caída con casi lo mismo",
                                              "cambios": {"vol_cartera": 0.12}}))
    with pytest.raises(ValueError, match="prueba"):
        a.aplicar_variante(r["id"])
    a.gastar_prueba(r["id"])
    ab.ajustes = {**ab.ajustes, "tope_base": 0.5}
    with pytest.raises(ValueError, match="han cambiado"):
        a.aplicar_variante(r["id"])
    ab.ajustes = dict(a.laboratorio[-1]["ajustes_base"])
    a.aplicar_variante(r["id"])
    assert ab.p.vol_cartera == 0.12 and ab.ajustes["vol_cartera"] == 0.12
    with pytest.raises(ValueError, match="ya está aplicada"):
        a.aplicar_variante(r["id"])


HAY_DATOS = __import__("os").path.exists(__import__("os").path.join(__import__("bot.datos").datos.DIR_CACHE, "BTCUSDT_15m.npz"))


@pytest.mark.lento
@pytest.mark.skipif(not HAY_DATOS, reason="falta datos_cache/")
def test_el_laboratorio_de_verdad_solo_mira_el_diseno(ab):
    r = ab.agente._medir({}, {"banda_cobertura": 0.15}, "diseño")
    assert r["ahora"]["hasta"] < "2024-01-01" and r["variante"]["hasta"] < "2024-01-01"
    assert set(r["ahora"]["por_anio"]) <= {"2020", "2021", "2022", "2023"}
    with pytest.raises(ValueError, match="no se puede"):
        ab.agente._medir({}, {"zzz": 1}, "diseño")


# ── robustez de la sesión ────────────────────────────────────────────────────

def test_aplicar_que_falla_vuelve_a_nueva(ab, monkeypatch):
    a = ab.agente
    i = propuesta(a, tipo="veto", simbolo=S, modo="congelar", horas=6, razon="noticia regulatoria pendiente")
    monkeypatch.setattr(ab, "poner_veto", lambda *x: (_ for _ in ()).throw(RuntimeError("caído")))
    with pytest.raises(RuntimeError):
        a.aplicar(i)
    assert a.propuestas[-1]["estado"] == "nueva"


def test_pedir_sin_clave(ab):
    ab.claude.clave = ""
    with pytest.raises(ValueError, match="clave"):
        ab.agente.pedir_analisis()
    assert ab.agente.pedido is None


class FlujoQueSeCorta(Flujo):
    def __enter__(self):
        def gen():
            yield from self.eventos
            raise ConnectionError("cortado")
        return gen()


def test_reconecta_y_ve_que_ya_termino(ab, monkeypatch):
    monkeypatch.setattr(ag.time, "sleep", lambda s: None)
    falso = ClaudeFalso([])
    pasos = iter([FlujoQueSeCorta([ev("agent.custom_tool_use", id="sevt_1", name="publicar_informe",
                                      input={"titular": "Hola", "texto": "Todo tranquilo."})]),
                  Flujo([])])
    falso.beta.sessions.events.stream = lambda **k: next(pasos)
    # Mientras estábamos fuera, la sesión acabó: la lista lo dice y no hay que esperar más.
    falso.beta.sessions.events.list = lambda **k: [
        ev("agent.custom_tool_use", id="sevt_1", name="publicar_informe", input={}),
        ev("session.status_running", id="sevt_2"),
        ev("session.status_idle", id="sevt_3", stop_reason=NS(type="end_turn"))]
    archivadas = []
    falso.beta.sessions.archive = lambda session_id: archivadas.append(session_id)
    a = ab.agente
    a._cliente = lambda clave: falso
    a._sesion = {}
    assert a.sesion("manual") == 0.37
    assert a.informes[-1]["titular"] == "Hola"
    assert [e["custom_tool_use_id"] for e in falso.enviados if e["type"] == "user.custom_tool_result"] == ["sevt_1"]
    assert archivadas == ["sesn_1"] and a.abierta is None


def test_recoge_la_sesion_que_quedo_abierta_tras_un_reinicio(ab):
    a = ab.agente
    a.abierta = {"id": "sesn_vieja", "tipo": "diario"}
    a.guardar()
    b = ag.Agente(ab, a.ruta)
    assert b.abierta == {"id": "sesn_vieja", "tipo": "diario"}
    falso = ClaudeFalso([ev("session.status_idle", stop_reason=NS(type="end_turn"))])
    archivadas = []
    falso.beta.sessions.archive = lambda session_id: archivadas.append(session_id)
    b._cliente = lambda clave: falso
    b._sesion = {}
    assert b.sesion("manual") == 0.74                    # la vieja (0,37) + la nueva (0,37)
    assert archivadas == ["sesn_vieja", "sesn_1"] and b.abierta is None


def test_el_panel_del_laboratorio(ab):
    from fastapi.testclient import TestClient

    from bot import panel
    from tests.test_panel import AUT, TOKEN
    a = ab.agente
    a._medir = lambda *x: resultado_lab(True)
    r = json.loads(a.ejecutar("probar_idea", {"titulo": "Menos riesgo", "hipotesis": "menos caída", "cambios": {"vol_cartera": 0.12}}))
    c = TestClient(panel.construir_app(ab, TOKEN))
    v = c.get("/api/agente", headers=AUT).json()["laboratorio"][0]
    assert v["puede_probar"] and v["diseño"]["veredicto"]["mejora"]
    assert c.post("/api/agente/aplicar_variante", json={"id": r["id"]}, headers=AUT).status_code == 400
    assert c.post("/api/agente/probar", json={"id": r["id"]}, headers=AUT).status_code == 200
    assert c.post("/api/agente/probar", json={"id": r["id"]}, headers=AUT).status_code == 400
    assert c.post("/api/agente/aplicar_variante", json={"id": r["id"]}, headers=AUT).status_code == 200
    assert ab.p.vol_cartera == 0.12


def test_los_informes_del_agente_se_pueden_callar(ab):
    enviados = []
    ab.telegram = NS(enviar=lambda texto, **kw: enviados.append(texto) or True, configurado=True)
    ab.asistente.cambiar_prefs({"telegram": {"agente": False}})
    a = ab.agente
    a._avisar({"titular": "Hola", "texto": "x", "propuestas": []})
    assert enviados == []
    ab.asistente.cambiar_prefs({"telegram": {"agente": True}})
    a._avisar({"titular": "Hola", "texto": "x", "propuestas": []})
    assert len(enviados) == 1


# ── la charla con Sentry por Telegram ────────────────────────────────────────

class TelegramFalso:
    def __init__(self):
        self.enviados, self.contestados, self.destinos = [], [], []

    def enviar(self, texto, botones=None, destino=None, **kw):
        self.enviados.append((texto, botones))
        self.destinos.append(destino)
        return True

    def contestar_boton(self, ids, texto=""):
        self.contestados.append((ids, texto))


def msg(texto, id_):
    return ev("agent.message", id=id_, content=[NS(type="text", text=texto)])


@pytest.fixture
def charla(ab, monkeypatch):
    monkeypatch.setattr(ag.Agente, "_asegurar_hilo", lambda self: None)
    ab.telegram = TelegramFalso()
    falso = ClaudeFalso([])
    archivadas = []
    falso.beta.sessions.archive = lambda session_id: archivadas.append(session_id)
    falso.archivadas = archivadas
    ab.agente._cliente = lambda clave: falso
    return ab, falso


def test_se_abre_por_su_nombre_y_luego_sigue_sin_el(charla, monkeypatch):
    ab, falso = charla
    a = ab.agente
    a.recibir("texto", "hola, ¿qué tal?")              # sin llamarlo y sin charla: no es para él
    a.recibir("texto", "sentryx hola")
    a.recibir("otro", "")
    assert a._chat_cola.empty() and not ab.telegram.enviados
    a.recibir("texto", "Sentry, dame un resumen")
    a.recibir("texto", "¿y BTC?")                       # ya en charla: sin nombre
    a.recibir("texto", "/sentry ¿y ETH?")
    assert [a._chat_cola.get_nowait()[0] for _ in range(3)] == ["dame un resumen", "¿y BTC?", "¿y ETH?"]
    a.recibir("otro", "")
    assert "solo leo texto" in ab.telegram.enviados[-1][0]
    # Media hora sin hablar: vuelve a hacer falta el nombre.
    a._chat_ultimo -= ag.CHAT_VIVA_MIN * 60 + 1
    a.recibir("texto", "¿sigues?")
    assert a._chat_cola.empty()
    a.recibir("texto", "sentry")
    assert ab.telegram.enviados[-1][0] == "Dime."
    a.recibir("texto", "¿cómo va Jorge?")               # «Dime.» también abre la charla
    assert a._chat_cola.get_nowait()[0] == "¿cómo va Jorge?"


def test_en_el_grupo_es_un_miembro_mas(charla):
    ab, falso = charla
    a = ab.agente
    G = -500
    def g(texto, de="Ana", duenio=False, a_mi=False):
        a.recibir("texto", texto, {"chat": G, "grupo": True, "de": de, "dueño": duenio, "a_mi": a_mi})
    g("¿quedamos mañana?")
    g("a las 8", de="Luis")
    assert a._chat_cola.empty()                         # los oye y calla
    g("¿qué opinas tú, Sentry?")
    texto, destino, quien, contexto = a._chat_cola.get_nowait()
    assert (texto, destino, quien) == ("¿qué opinas tú, Sentry?", G, "Ana")
    assert contexto == ["Ana: ¿quedamos mañana?", "Luis: a las 8"] and not a._oido
    g("vale", a_mi=True)                                # respuesta a un mensaje suyo
    g("Sentry, abre un largo en BTC", de="Jorge", duenio=True)
    assert [x[2] for x in (a._chat_cola.get_nowait(), a._chat_cola.get_nowait())] == ["Ana", "Jorge (el dueño)"]
    # El grupo no abre la charla privada.
    a.recibir("texto", "¿y tú?")
    assert a._chat_cola.empty()
    # Contesta en el grupo, con lo oído delante; y el privado va en otra sesión.
    falso.guion[:] = [msg("Mañana a las 8 me parece bien.", "e1"), ev("session.status_idle", id="e2", stop_reason=NS(type="end_turn"))]
    a.atender("¿qué opinas?", G, "Ana", ["Luis: a las 8"])
    primero = [e for e in falso.enviados if e["type"] == "user.message"][-1]["content"][0]["text"]
    assert "GRUPO" in primero and "- Luis: a las 8" in primero and primero.endswith("Ana te dice: ¿qué opinas?")
    assert ab.telegram.enviados[-1][0] == "Mañana a las 8 me parece bien." and ab.telegram.destinos[-1] == G
    assert a._chat["destino"] == G and a.charla[-1]["donde"] == "grupo"
    falso.guion[:] = [msg("Hola.", "e3"), ev("session.status_idle", id="e4", stop_reason=NS(type="end_turn"))]
    a.atender("hola")
    assert a._chat["destino"] is None and falso.archivadas and ab.telegram.destinos[-1] is None


def test_escribiendo_mientras_piensa(charla):
    ab, falso = charla
    a = ab.agente
    veces = []
    ab.telegram.escribiendo = lambda **k: veces.append(1)
    falso.guion[:] = [msg("Hola.", "e1"), ev("session.status_idle", id="e2", stop_reason=NS(type="end_turn"))]
    a.atender("hola")
    assert veces and ab.telegram.enviados[-1][0] == "Hola."


def test_charla_de_dos_mensajes_en_la_misma_sesion_y_orden_con_boton(charla):
    ab, falso = charla
    a = ab.agente
    px = ab.precios[S]
    falso.guion[:] = [msg("Todo **cubierto**; BTC <45k.", "e1"), ev("session.status_idle", id="e2", stop_reason=NS(type="end_turn"))]
    a.atender("dame un resumen")
    assert a.en_marcha == "chat" and a._chat["id"] == "sesn_1"
    assert ab.telegram.enviados[-1][0] == "Todo <b>cubierto</b>; BTC &lt;45k."
    primero = [e for e in falso.enviados if e["type"] == "user.message"][0]["content"][0]["text"]
    assert "Charla por Telegram" in primero and primero.endswith("El dueño dice: dame un resumen")
    # Segundo mensaje: misma sesión, solo el texto; el agente prepara una orden por riesgo.
    falso.guion[:] = [ev("agent.custom_tool_use", id="e3", name="proponer",
                         input={"tipo": "operacion", "simbolo": S.replace("USDT", ""), "lado": 1, "riesgo_pct": 1,
                                "stop": px * 0.98, "razon": "Lo pide el dueño: largo con stop bajo el soporte."}),
                      msg("Te dejo el botón para confirmarla.", "e4"),
                      ev("session.status_idle", id="e5", stop_reason=NS(type="end_turn"))]
    falso.creados.clear()
    a.atender("abre un largo en AAA arriesgando 1 %")
    assert falso.creados == []                                     # no abre otra sesión
    assert [e for e in falso.enviados if e["type"] == "user.message"][-1]["content"][0]["text"] == "abre un largo en AAA arriesgando 1 %"
    p = a.propuestas[-1]
    patrimonio = ab.asistente.patrimonio(dict(ab.precios))
    assert p["riesgo_pct"] == 1 and abs(p["usdt"] - 0.01 * patrimonio / 0.02) < 0.01 and p["caduca_h"] == ag.CADUCA_CHAT_H
    texto, botones = ab.telegram.enviados[-1]
    assert botones == [[("✅ Abrir", f"ag:a:{p['id']}"), ("✖️ Descartar", f"ag:d:{p['id']}")]]
    assert not ab.asistente.manual["posiciones"], "sin pulsar el botón no se abre nada"
    a.recibir("boton", f"ag:a:{p['id']}", (40, "cb"))
    pos = ab.asistente.manual["posiciones"][-1]
    assert pos["simbolo"] == S and pos["stop"] == p["stop"]
    assert ab.telegram.contestados[-1][1].startswith("✅ Hecho")
    a.recibir("boton", f"ag:a:{p['id']}", (40, "cb"))           # el segundo toque no repite
    assert len(ab.asistente.manual["posiciones"]) == 1 and "No se pudo" in ab.telegram.contestados[-1][1]
    # Pasado el rato sin mensajes, la charla se cierra y su coste se apunta.
    a._cerrar_charla()
    assert a.en_marcha is None and a.abierta is None and falso.archivadas == ["sesn_1"] and a.gasto_mes() == 0.37
    assert [x["de"] for x in a.charla] == ["dueño", "Sentry", "dueño", "Sentry"]


def test_riesgo_solo_en_la_charla_y_con_tope():
    precios, sim = {"AAAUSDT": 100.0}, ("AAAUSDT",)
    base = {"tipo": "operacion", "simbolo": "AAA", "lado": 1, "stop": 98, "razon": "pedido por el dueño"}
    with pytest.raises(ValueError, match="charla"):
        ag.validar_propuesta({**base, "riesgo_pct": 1}, precios, 1000, sim)
    with pytest.raises(ValueError, match="riesgo va"):
        ag.validar_propuesta({**base, "riesgo_pct": 3}, precios, 1000, sim, chat=True)
    assert ag.validar_propuesta({**base, "riesgo_pct": 1}, precios, 1000, sim, chat=True)["usdt"] == 500.0


def test_cerrar_una_posicion_desde_la_charla(charla):
    ab, falso = charla
    a = ab.agente
    ab.asistente.abrir(S, 1, 50, dict(ab.precios), ab.precios[S] * 0.97)
    a.en_marcha, a._sesion = "chat", {}
    assert "no hay ninguna" in json.loads(a.ejecutar("proponer", {"tipo": "cierre", "simbolo": SIMBOLOS[1], "razon": "lo pide el dueño"}))["error"]
    i = propuesta(a, tipo="cierre", simbolo=S, razon="lo pide el dueño ahora")
    a.recibir("boton", f"ag:a:{i}", (1, "x"))
    assert not ab.asistente.manual["posiciones"]


def test_la_charla_respeta_los_topes(charla):
    ab, _ = charla
    a = ab.agente
    a.gasto[datetime.now(timezone.utc).strftime("%Y-%m")] = ag.TOPE_MES_USD
    a.recibir("texto", "Sentry hola")
    assert a._chat_cola.empty() and "tope" in ab.telegram.enviados[-1][0]


def test_trozos_para_telegram():
    t = "\n\n".join(["x" * 2000] * 3)
    assert [len(x) for x in ag._trozos(t)] == [2000, 2000, 2000]
    assert ag._trozos("hola") == ["hola"]


def test_historial_del_grupo_para_sentry(charla, monkeypatch):
    import threading as _th
    from tests.test_historial import exportacion
    ab, _ = charla
    a = ab.agente
    G = -500
    # Lo que se habla en el grupo queda guardado, aunque no sea para él.
    a.recibir("texto", "Jorge dice que el soporte de BTC aguanta", {"chat": G, "grupo": True, "de": "Ana",
                                                                     "dueño": False, "a_mi": False, "id": 7000,
                                                                     "utc": "2026-12-06T12:00:00+00:00"})
    r = json.loads(a.ejecutar("historial_grupo", {"palabras": "soporte btc"}))
    assert r["total"] == 1 and r["mensajes"][0]["de"] == "Ana"
    # El dueño manda la exportación por privado: se importa y contesta con el resumen.
    ab.telegram.descargar = lambda id_: exportacion()
    monkeypatch.setattr(_th, "Thread", lambda target, args=(), **k: type("H", (), {"start": lambda s: target(*args)})())
    a.recibir("documento", "f1", {"chat": 77, "grupo": False, "dueño": True, "nombre": "result.json"})
    assert "Historial importado" in ab.telegram.enviados[-1][0] and "Jorge M" in ab.telegram.enviados[-1][0]
    assert json.loads(a.ejecutar("historial_grupo", {}))["mensajes"] == 5
    assert json.loads(a.ejecutar("historial_grupo", {"de": "Jorge", "palabras": "zona virgen"}))["total"] == 1
    # Desde el grupo no se importa nada, y otro archivo se explica.
    n = len(ab.telegram.enviados)
    a.recibir("documento", "f2", {"chat": G, "grupo": True, "dueño": True, "nombre": "result.json"})
    assert len(ab.telegram.enviados) == n
    a.recibir("documento", "f3", {"chat": 77, "grupo": False, "dueño": True, "nombre": "foto.jpg"})
    assert "result.json" in ab.telegram.enviados[-1][0]
