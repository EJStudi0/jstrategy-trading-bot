"""El historial del grupo de Telegram del dueño, para que Sentry lo consulte (añadido el 2026-12-06 a petición
del dueño: «los mensajes anteriores de Jorge tienen mucha información valiosa»).

Dos fuentes, en la misma base:
- lo que se habla desde que Sentry está en el grupo (lo guarda la escucha de Telegram, mensaje a mensaje);
- lo anterior, de una exportación de Telegram Desktop («Exportar historial del chat», formato JSON) que el dueño
  manda al bot por privado: `result.json` tal cual o dentro de un .zip. Un bot no puede leer mensajes antiguos
  por sí mismo.

Son conversaciones de personas: la base (`historial_grupo.db`) NO va a git y no sale del servidor salvo lo que
Sentry lea con su herramienta. Búsqueda de texto completo (SQLite FTS5, sin acentos ni mayúsculas).
"""
from __future__ import annotations

import io
import json
import logging
import os
import sqlite3
import threading
import zipfile
from datetime import datetime, timezone
from typing import Optional

log = logging.getLogger("jorge.historial")

RUTA = "historial_grupo.db"
MAX_JSON = 400 * 1024 * 1024        # lo que se acepta descomprimido (una exportación de años, solo texto, cabe)
MAX_TEXTO = 1500                     # por mensaje, al dárselo a Sentry


def _texto(t) -> str:
    """El campo `text` de la exportación: una cadena o una lista de trozos (cadenas o {"type", "text"})."""
    if isinstance(t, str):
        return t
    if isinstance(t, list):
        return "".join(x if isinstance(x, str) else str((x or {}).get("text", "")) for x in t)
    return ""


def _utc_de_unix(x) -> Optional[str]:
    try:
        return datetime.fromtimestamp(int(x), timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError, OverflowError):
        return None


class Historial:
    def __init__(self, ruta: str = RUTA):
        self.ruta = ruta
        self._lock = threading.Lock()
        with self._con() as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS mensajes (
                    clave TEXT PRIMARY KEY,          -- 'm<id de Telegram>' o 's<hora>' (respuestas de Sentry)
                    id INTEGER, utc TEXT NOT NULL, de TEXT, texto TEXT NOT NULL,
                    resp INTEGER, adjunto TEXT, fuente TEXT);
                CREATE INDEX IF NOT EXISTS mensajes_utc ON mensajes(utc);
                CREATE VIRTUAL TABLE IF NOT EXISTS busca USING fts5(
                    texto, de, content='mensajes', content_rowid='rowid', tokenize='unicode61 remove_diacritics 2');
                CREATE TRIGGER IF NOT EXISTS mensajes_ai AFTER INSERT ON mensajes BEGIN
                    INSERT INTO busca(rowid, texto, de) VALUES (new.rowid, new.texto, new.de); END;
                CREATE TABLE IF NOT EXISTS datos (k TEXT PRIMARY KEY, v TEXT);
            """)
            if "de_id" not in {r[1] for r in c.execute("PRAGMA table_info(mensajes)")}:
                c.execute("ALTER TABLE mensajes ADD COLUMN de_id TEXT")   # id fijo de Telegram: el nombre se cambia
        try:
            os.chmod(ruta, 0o600)          # conversaciones de personas: solo el dueño de la máquina (es compartida)
        except OSError:
            pass

    def _con(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.ruta, timeout=30)
        c.row_factory = sqlite3.Row
        return c

    # ── guardar ──

    def guardar(self, id_: Optional[int], utc: str, de: str, texto: str, resp: Optional[int] = None,
                adjunto: Optional[str] = None, fuente: str = "vivo", de_id: Optional[str] = None) -> None:
        if not texto and not adjunto:
            return
        clave = f"m{id_}" if id_ is not None else f"s{utc}{hash(texto) & 0xffff:04x}"
        with self._lock, self._con() as c:
            c.execute("INSERT OR IGNORE INTO mensajes(clave, id, utc, de, texto, resp, adjunto, fuente, de_id) "
                      "VALUES (?,?,?,?,?,?,?,?,?)", (clave, id_, utc, de or "", texto or "", resp, adjunto, fuente, de_id))

    def importar(self, datos: bytes, nombre: str = "", ignorar_de: tuple = ()) -> dict:
        """Una exportación de Telegram Desktop (JSON, o un .zip con result.json). Lo repetido se salta."""
        if nombre.lower().endswith(".zip") or datos[:2] == b"PK":
            with zipfile.ZipFile(io.BytesIO(datos)) as z:
                candidatos = [i for i in z.infolist() if i.filename.rsplit("/", 1)[-1] == "result.json"]
                if not candidatos:
                    raise ValueError("el .zip no trae result.json (exporta en formato JSON)")
                info = min(candidatos, key=lambda i: i.filename.count("/"))
                if info.file_size > MAX_JSON:
                    raise ValueError("la exportación es demasiado grande")
                with z.open(info) as f:
                    datos = f.read(MAX_JSON + 1)
        if len(datos) > MAX_JSON:
            raise ValueError("la exportación es demasiado grande")
        try:
            doc = json.loads(datos.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("no es un JSON de Telegram (exporta en formato «JSON legible por máquina»)") from None
        if not isinstance(doc, dict) or not isinstance(doc.get("messages"), list):
            raise ValueError("no parece la exportación de un chat (falta «messages»); exporta un solo chat")
        filas, autores = [], {}
        ignorar = {x.lower() for x in ignorar_de if x}
        for m in doc["messages"]:
            if not isinstance(m, dict) or m.get("type") != "message":
                continue
            de = str(m.get("from") or m.get("actor") or "")
            if de.lower() in ignorar:
                continue
            texto = _texto(m.get("text"))
            adjunto = next((k for k in ("photo", "file", "sticker_emoji", "media_type") if m.get(k)), None)
            if not texto and not adjunto:
                continue
            utc = _utc_de_unix(m.get("date_unixtime")) or str(m.get("date") or "")
            if not utc:
                continue
            id_ = m.get("id") if isinstance(m.get("id"), int) else None
            filas.append((f"m{id_}" if id_ is not None else f"e{utc}{len(filas)}", id_, utc, de, texto,
                          m.get("reply_to_message_id") if isinstance(m.get("reply_to_message_id"), int) else None,
                          adjunto, "exportacion", str(m.get("from_id") or m.get("actor_id") or "") or None))
            autores[de] = autores.get(de, 0) + 1
        with self._lock, self._con() as c:
            antes = c.execute("SELECT COUNT(*) FROM mensajes").fetchone()[0]
            c.executemany("INSERT OR IGNORE INTO mensajes(clave, id, utc, de, texto, resp, adjunto, fuente, de_id) "
                          "VALUES (?,?,?,?,?,?,?,?,?)", filas)
            nuevos = c.execute("SELECT COUNT(*) FROM mensajes").fetchone()[0] - antes
            c.execute("INSERT OR REPLACE INTO datos(k, v) VALUES ('chat', ?)", (str(doc.get("name") or ""),))
        fechas = sorted(f[2] for f in filas)
        log.info("Historial: importados %d mensajes nuevos de %d", nuevos, len(filas))
        return {"chat": doc.get("name") or "", "leidos": len(filas), "nuevos": nuevos,
                "desde": fechas[0][:10] if fechas else None, "hasta": fechas[-1][:10] if fechas else None,
                "autores": sorted(autores.items(), key=lambda x: -x[1])[:8]}

    # ── consultar (la herramienta de Sentry) ──

    def resumen(self) -> dict:
        with self._con() as c:
            n, desde, hasta = c.execute("SELECT COUNT(*), MIN(utc), MAX(utc) FROM mensajes").fetchone()
            autores = c.execute("SELECT de, de_id, COUNT(*) n FROM mensajes GROUP BY de, de_id ORDER BY n DESC LIMIT 15").fetchall()
            chat = c.execute("SELECT v FROM datos WHERE k='chat'").fetchone()
        return {"mensajes": n, "desde": desde, "hasta": hasta, "chat": chat[0] if chat else None,
                "autores": [{"de": a["de"], "de_id": a["de_id"], "mensajes": a["n"]} for a in autores]}

    def buscar(self, palabras: str = "", de: str = "", desde: str = "", hasta: str = "", n: int = 40,
               alrededor: Optional[int] = None, orden: str = "recientes") -> dict:
        """Mensajes que cumplen todo lo dado, en orden de fecha. `palabras`: búsqueda de texto completo (todas
        las palabras; «"frase exacta"», prefijo*, OR). `alrededor`: los mensajes que rodean al de ese id."""
        n = max(1, min(int(n or 40), 100))
        where, args = [], []
        with self._con() as c:
            if alrededor is not None:
                fila = c.execute("SELECT utc FROM mensajes WHERE id=?", (int(alrededor),)).fetchone()
                if not fila:
                    return {"error": f"no hay mensaje con id {alrededor}"}
                previos = c.execute("SELECT * FROM mensajes WHERE utc<=? ORDER BY utc DESC LIMIT ?",
                                    (fila["utc"], n // 2 + 1)).fetchall()
                despues = c.execute("SELECT * FROM mensajes WHERE utc>? ORDER BY utc LIMIT ?",
                                    (fila["utc"], n // 2)).fetchall()
                filas = list(reversed(previos)) + list(despues)
                return {"mensajes": [self._fila(f) for f in filas]}
            sql = "SELECT m.* FROM mensajes m"
            if palabras.strip():
                sql += " JOIN busca ON busca.rowid = m.rowid"
                where.append("busca MATCH ?")
                args.append(_consulta(palabras))
            if de.strip():                      # por nombre visible o por id fijo (user123…)
                where.append("(m.de LIKE ? OR m.de_id = ?)")
                args += [f"%{de.strip()}%", de.strip()]
            if desde.strip():
                where.append("m.utc >= ?")
                args.append(desde.strip())
            if hasta.strip():
                where.append("m.utc < ?")
                args.append(hasta.strip() + ("T99" if len(hasta.strip()) == 10 else ""))
            if where:
                sql += " WHERE " + " AND ".join(where)
            total_sql = sql.replace("SELECT m.*", "SELECT COUNT(*)", 1)
            sql += " ORDER BY m.utc " + ("ASC" if orden == "antiguos" else "DESC") + " LIMIT ?"
            try:
                total = c.execute(total_sql, args).fetchone()[0]
                filas = c.execute(sql, args + [n]).fetchall()
            except sqlite3.OperationalError:
                return {"error": "no entendí la búsqueda; usa palabras sueltas o una frase entre comillas"}
        filas = sorted(filas, key=lambda f: f["utc"])
        return {"total": total, "devueltos": len(filas), "mensajes": [self._fila(f) for f in filas]}

    @staticmethod
    def _fila(f) -> dict:
        d = {"id": f["id"], "fecha": f["utc"][:16].replace("T", " "), "de": f["de"], "texto": f["texto"][:MAX_TEXTO]}
        if f["de_id"]:
            d["de_id"] = f["de_id"]
        if f["resp"]:
            d["responde_a"] = f["resp"]
        if f["adjunto"]:
            d["adjunto"] = f["adjunto"]
        return d


def _consulta(palabras: str) -> str:
    """Lo que escribe Sentry, a una consulta FTS5 segura: cada palabra entre comillas (salvo OR y prefijo*)."""
    import re
    trozos = re.findall(r'"[^"]+"|\S+', palabras)
    out = []
    for t in trozos:
        if t == "OR":
            out.append("OR")
        elif t.startswith('"'):
            out.append('"' + t.strip('"').replace('"', "") + '"')
        else:
            limpio = re.sub(r"[^\w*]", "", t)
            if not limpio.strip("*"):
                continue
            pref = limpio.endswith("*")
            out.append('"' + limpio.strip("*") + '"' + ("*" if pref else ""))
    return " ".join(out) or '""'
