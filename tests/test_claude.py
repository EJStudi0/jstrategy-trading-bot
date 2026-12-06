"""Clave de Claude: se comprueba, se guarda con permisos 600, no sale nunca al panel y se puede quitar."""
import os
import stat

import pytest

from bot import claude as cl

CLAVE = "sk-ant-api03-" + "x" * 40


def con(respuesta):
    llamadas = []

    def comprobar(clave):
        llamadas.append(clave)
        if isinstance(respuesta, Exception):
            raise respuesta
        return respuesta
    return comprobar, llamadas


def test_guarda_la_clave_buena_con_permisos_de_solo_el_usuario(tmp_path):
    ruta = tmp_path / ".env.claude"
    f, llamadas = con("ok")
    c = cl.ClaveClaude(str(ruta), comprobar=f)
    e = c.poner_clave("  " + CLAVE + "\n")
    assert llamadas == [CLAVE]
    assert e == {"configurada": True, "saldo": True, "comprobada": e["comprobada"]}
    assert CLAVE not in str(e)
    assert ruta.read_text() == f"ANTHROPIC_API_KEY={CLAVE}\n"
    assert stat.S_IMODE(os.stat(ruta).st_mode) == 0o600
    assert cl.ClaveClaude(str(ruta), comprobar=f).configurada      # sobrevive a un reinicio


def test_sin_saldo_se_guarda_pero_lo_dice(tmp_path):
    f, _ = con("sin_saldo")
    c = cl.ClaveClaude(str(tmp_path / ".env.claude"), comprobar=f)
    assert c.poner_clave(CLAVE)["saldo"] is False and c.configurada


@pytest.mark.parametrize("respuesta, texto", [
    ("mala", "no reconoce"), ("sin_espacio", "espacio de trabajo"), ("sin_red", "No pude hablar"), (ConnectionError("HTTP 500"), "error inesperado")])
def test_lo_que_falla_no_se_guarda(tmp_path, respuesta, texto):
    ruta = tmp_path / ".env.claude"
    f, _ = con(respuesta)
    c = cl.ClaveClaude(str(ruta), comprobar=f)
    with pytest.raises(ValueError, match=texto):
        c.poner_clave(CLAVE)
    assert not c.configurada and not ruta.exists()


def test_forma_equivocada_ni_siquiera_llama(tmp_path):
    f, llamadas = con("ok")
    c = cl.ClaveClaude(str(tmp_path / ".env.claude"), comprobar=f)
    with pytest.raises(ValueError, match="sk-ant-"):
        c.poner_clave("123456789:" + "A" * 35)
    assert llamadas == []


def test_quitar_borra_el_fichero(tmp_path):
    ruta = tmp_path / ".env.claude"
    f, _ = con("ok")
    c = cl.ClaveClaude(str(ruta), comprobar=f)
    c.poner_clave(CLAVE)
    assert c.quitar() == {"configurada": False, "saldo": None, "comprobada": None}
    assert not ruta.exists()
    with pytest.raises(ValueError):
        c.comprobar()


def test_el_panel_pone_la_clave_y_no_la_devuelve(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from bot import panel
    from tests.test_panel import AUT, TOKEN, cliente as _fixture  # noqa: F401
    b = _fixture.__wrapped__(tmp_path, monkeypatch)
    f, _ = con("ok")
    b.bot.claude = cl.ClaveClaude(str(tmp_path / ".env.claude"), comprobar=f)
    c = TestClient(panel.construir_app(b.bot, TOKEN))
    assert c.post("/api/asistente/claude", json={"paso": "clave", "clave": CLAVE}).status_code == 401
    r = c.post("/api/asistente/claude", json={"paso": "clave", "clave": CLAVE}, headers=AUT)
    assert r.status_code == 200 and r.json()["configurada"] and CLAVE not in r.text
    g = c.get("/api/asistente", headers=AUT)
    assert g.json()["claude"]["configurada"] and CLAVE not in g.text
    assert c.post("/api/asistente/claude", json={"paso": "clave", "clave": "nada"}, headers=AUT).status_code == 400
