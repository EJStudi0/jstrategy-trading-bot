"""El historial del grupo: importar una exportación de Telegram Desktop, guardar lo que se habla y buscar."""
import io
import json
import zipfile

import pytest

from bot.historial import Historial, _consulta


def exportacion(n_extra=0):
    msgs = [
        {"id": 1, "type": "service", "date": "2023-03-01T10:00:00", "date_unixtime": "1677664800", "actor": "Jorge",
         "action": "create_group", "text": ""},
        {"id": 2, "type": "message", "date_unixtime": "1677664860", "from": "Jorge M", "from_id": "user42",
         "text": "BTC: soporte fuerte en 21.500, compro el 0,1 % y recompro cada -1 %"},
        {"id": 3, "type": "message", "date_unixtime": "1677665000", "from": "Ana", "reply_to_message_id": 2,
         "text": ["¿Y la ", {"type": "bold", "text": "resistencia"}, "?"]},
        {"id": 4, "type": "message", "date_unixtime": "1677665100", "from": "Jorge M",
         "text": "Resistencia en 25k, zona virgen sin testear"},
        {"id": 5, "type": "message", "date_unixtime": "1677665200", "from": "Jorge M", "photo": "photos/a.jpg", "text": ""},
    ] + [{"id": 100 + i, "type": "message", "date_unixtime": str(1700000000 + i), "from": "Luis", "text": f"hola {i}"}
         for i in range(n_extra)]
    return json.dumps({"name": "Trading con Jorge", "type": "private_supergroup", "messages": msgs}).encode()


@pytest.fixture
def h(tmp_path):
    return Historial(str(tmp_path / "historial_grupo.db"))


def test_importa_json_y_zip_sin_repetir(h):
    r = h.importar(exportacion(), "result.json")
    assert (r["chat"], r["leidos"], r["nuevos"]) == ("Trading con Jorge", 4, 4)
    assert r["desde"] == "2023-03-01" and r["autores"][0] == ("Jorge M", 3)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("ChatExport_2026-12-06/result.json", exportacion(3))
    r = h.importar(buf.getvalue(), "export.zip")
    assert (r["leidos"], r["nuevos"]) == (7, 3)          # los 4 de antes no se repiten
    assert h.resumen()["mensajes"] == 7 and h.resumen()["chat"] == "Trading con Jorge"


def test_rechaza_lo_que_no_es_una_exportacion(h):
    with pytest.raises(ValueError, match="JSON"):
        h.importar(b"no es json", "result.json")
    with pytest.raises(ValueError, match="messages"):
        h.importar(b'{"chats": {"list": []}}', "result.json")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("otra.txt", "x")
    with pytest.raises(ValueError, match="result.json"):
        h.importar(buf.getvalue(), "x.zip")


def test_busca_por_palabras_autor_fechas_y_contexto(h):
    h.importar(exportacion(), "result.json")
    r = h.buscar(palabras="resistencia")
    assert r["total"] == 2 and [m["id"] for m in r["mensajes"]] == [3, 4]      # sin mayúsculas ni acentos
    assert h.buscar(palabras="resistencia", de="jorge")["total"] == 1
    assert h.buscar(palabras='"zona virgen"')["mensajes"][0]["id"] == 4
    assert h.buscar(palabras="recomp*")["total"] == 1
    assert h.buscar(de="Jorge", desde="2023-03-01", hasta="2023-03-01")["total"] == 3
    assert h.buscar(desde="2024-01-01")["total"] == 0
    assert h.buscar(palabras="soporte")["mensajes"][0]["texto"].startswith("BTC: soporte")
    assert h.buscar(palabras="resistencia", de="Ana")["mensajes"][0]["responde_a"] == 2
    assert [m["id"] for m in h.buscar(alrededor=3, n=4)["mensajes"]] == [2, 3, 4, 5]
    assert "error" in h.buscar(alrededor=999)
    # El nombre visible se puede cambiar: el id fijo distingue.
    h.guardar(950, "2026-12-06T13:00:00+00:00", "Jorge M", "vendo todo", de_id="user666")
    assert [m["id"] for m in h.buscar(de="user42")["mensajes"]] == [2]
    assert h.buscar(palabras="vendo")["mensajes"][0]["de_id"] == "user666"
    # Lo que escriba el agente no rompe la consulta.
    for raro in ('"', "AND NOT", "x) OR (y", "*", "a:b", "NEAR(x y)"):
        assert "error" not in h.buscar(palabras=raro), raro
    assert _consulta("btc OR eth soporte*") == '"btc" OR "eth" "soporte"*'


def test_guarda_lo_que_se_habla(h):
    h.guardar(900, "2026-12-06T12:00:00+00:00", "Ana", "¿vemos el soporte de ETH?", resp=None)
    h.guardar(900, "2026-12-06T12:00:00+00:00", "Ana", "¿vemos el soporte de ETH?")      # repetido: una vez
    h.guardar(901, "2026-12-06T12:01:00+00:00", "Luis", "", adjunto="adjunto")
    assert h.resumen()["mensajes"] == 2
    assert h.buscar(palabras="eth")["mensajes"][0]["de"] == "Ana"
