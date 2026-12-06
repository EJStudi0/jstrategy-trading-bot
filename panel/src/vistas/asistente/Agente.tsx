// Sub-pestaña «Agente»: lo que Claude ve del mercado y lo que propone. Nada se aplica solo: cada
// propuesta lleva su botón. Debajo, cómo le va (marcador), su cuaderno y lo que gasta.
import { BookOpen, Brain, Lightbulb, ListChecks, Sparkles, Trophy } from "lucide-react";
import { Boton, Chip, Panel, Vacio, colorSigno, cx } from "../../componentes/ui";
import { useAgente, useAgenteActivo, useAplicarPropuesta, useDescartarPropuesta, usePedirAnalisis } from "../../hooks/datos";
import { base } from "../../lib/derivados";
import { dinero, momento, pct, precio, signoDe, valido } from "../../lib/formato";
import type { Agente as TAgente, PropuestaAgente } from "../../tipos";
import { BotonT, InterruptorFila, Resultado } from "./comunes";

const VETO: Record<string, string> = { congelar: "Que el bot no toque", cubrir: "Cubrir del todo", cerrar: "Salir de" };

function queEs(p: PropuestaAgente): string {
  const m = p.simbolo ? base(p.simbolo) : "";
  if (p.tipo === "veto") return `${VETO[p.modo ?? ""] ?? p.modo} ${m} durante ${p.horas} h`;
  if (p.tipo === "operacion")
    return `${p.lado === 1 ? "Largo" : "Corto"} en ${m} con ${dinero(p.usdt)} · stop ${precio(p.stop)}${valido(p.objetivo) ? ` · objetivo ${precio(p.objetivo)}` : ""}`;
  if (p.tipo === "vigilar") return `Avisar si ${m} cruza ${precio(p.precio)}`;
  return p.titulo ?? "Idea";
}

const ESTADO: Record<PropuestaAgente["estado"], { tono: "acento" | "sube" | "neutro"; texto: string }> = {
  nueva: { tono: "acento", texto: "Nueva" },
  aplicada: { tono: "sube", texto: "Aplicada" },
  descartada: { tono: "neutro", texto: "Descartada" },
};

/** Nombre de la web de una fuente; si la dirección viene rota, la dirección tal cual. */
function web(u: string): string {
  try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return u; }
}

function Resultadito({ rotulo, v }: { rotulo: string; v: number | null }) {
  if (!valido(v)) return <span className="text-texto-3">{rotulo}: pendiente</span>;
  return <span className={colorSigno(signoDe(v))}>{rotulo}: {pct(v, 1, true)}</span>;
}

function Propuesta({ p }: { p: PropuestaAgente }) {
  const aplicar = useAplicarPropuesta();
  const descartar = useDescartarPropuesta();
  const e = ESTADO[p.estado];
  return (
    <li className="grid gap-2 px-4 py-3 text-[13px]">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-semibold text-texto">{queEs(p)}</span>
        <Chip tono={e.tono}>{e.texto}</Chip>
        {p.tipo === "idea" && <Chip tono="aviso">Idea de regla</Chip>}
        <span className="ml-auto text-xs text-texto-3">{momento(p.utc)} · confianza {p.confianza}</span>
      </div>
      <p className="leading-relaxed text-texto-2">{p.razon}</p>
      {p.tipo === "idea" && (
        <dl className="grid gap-1 text-xs leading-relaxed text-texto-2">
          <div><dt className="inline font-semibold text-texto">Hipótesis: </dt><dd className="inline">{p.hipotesis}</dd></div>
          <div><dt className="inline font-semibold text-texto">Cómo medirla: </dt><dd className="inline">{p.como_medirla}</dd></div>
        </dl>
      )}
      {p.fuentes.length > 0 && (
        <p className="flex flex-wrap gap-x-3 gap-y-1 text-xs">
          {p.fuentes.map((u) => (
            <a key={u} href={u} target="_blank" rel="noreferrer" className="max-w-full truncate text-acento underline">{web(u)}</a>
          ))}
        </p>
      )}
      {valido(p.sesgo) && p.sesgo !== 0 && (
        <p className="flex gap-3 text-xs"><Resultadito rotulo="a 24 h" v={p.a_24h} /><Resultadito rotulo="a 7 días" v={p.a_7d} /></p>
      )}
      {p.aplicable && (
        <div className="flex flex-wrap items-center gap-2">
          <BotonT variante="primario" className="h-10" disabled={aplicar.isPending} onClick={() => aplicar.mutate({ id: p.id })}>Aplicar</BotonT>
          <BotonT variante="fantasma" className="h-10" disabled={descartar.isPending} onClick={() => descartar.mutate({ id: p.id })}>Descartar</BotonT>
          <Resultado m={aplicar} ok="Aplicada" />
          <Resultado m={descartar} />
        </div>
      )}
      {p.estado === "nueva" && !p.aplicable && p.tipo !== "idea" && <p className="text-xs text-texto-3">Caducada: el mercado ya no es el de entonces.</p>}
    </li>
  );
}

function Cabecera({ ag }: { ag: TAgente }) {
  const activo = useAgenteActivo();
  const pedir = usePedirAnalisis();
  const ultimo = ag.informes[0];
  return (
    <Panel titulo="Lo último del agente" icono={<Brain />} className="col-span-12"
      acciones={ag.en_marcha ? <Chip tono="aviso">Analizando…</Chip> : ag.activo ? <Chip tono="sube">Activo</Chip> : <Chip>Apagado</Chip>}>
      <div className="grid gap-3 text-[13px]">
        {ultimo ? (
          <article className="grid gap-1.5">
            <p className="text-xs text-texto-3">{momento(ultimo.utc)}</p>
            <h3 className="text-[15px] font-semibold text-texto">{ultimo.titular}</h3>
            <p className="whitespace-pre-line leading-relaxed text-texto-2">{ultimo.texto}</p>
          </article>
        ) : (
          <p className="leading-relaxed text-texto-2">
            Todavía no ha hecho ningún análisis. Cada día, pasadas las {ag.hora_diario_utc}:00 UTC, mira el mercado y la estrategia de Jorge, y te deja un informe y sus propuestas.
          </p>
        )}
        {ag.ultimo_error && <p className="text-xs text-baja">El último análisis falló ({ag.ultimo_error}). Lo vuelve a intentar en el siguiente turno.</p>}
        <div className="flex flex-wrap items-center gap-3">
          <Boton className="h-10" disabled={pedir.isPending || !!ag.en_marcha || ag.manuales_hoy >= ag.manuales_max || !ag.conectado}
            onClick={() => pedir.mutate({})}>
            <Sparkles className="size-4" />{ag.en_marcha ? "Analizando…" : "Analizar ahora"}
          </Boton>
          <span className="text-xs text-texto-3">{ag.manuales_hoy} de {ag.manuales_max} hoy</span>
          <Resultado m={pedir} ok="Pedido" />
        </div>
        <InterruptorFila marcado={ag.activo} disabled={activo.isPending} alCambiar={(x) => activo.mutate({ activo: x })}>
          <span className="block text-[13px] font-semibold text-texto">Análisis automáticos</span>
          <span className="block text-xs text-texto-3">Uno al día, otro si Bitcoin se mueve un 5 % en 4 horas, y un repaso los domingos. Apagado, solo analiza cuando lo pides.</span>
        </InterruptorFila>
        {!ag.conectado && <p className="text-xs text-aviso">Falta la clave de Claude: ponla en Ajustes.</p>}
      </div>
    </Panel>
  );
}

function Marcador({ ag }: { ag: TAgente }) {
  const m = ag.marcador;
  const fila = (rotulo: string, x: TAgente["marcador"]["a_24h"]) => (
    <div className="flex items-baseline justify-between gap-3 py-1.5">
      <span className="text-texto-2">{rotulo}</span>
      <span className="num text-right">
        {x.n ? <>{x.a_favor_pct} % a favor · media <span className={colorSigno(signoDe(x.media_pct))}>{pct(x.media_pct, 2, true)}</span> · {x.n}</> : <span className="text-texto-3">sin datos aún</span>}
      </span>
    </div>
  );
  return (
    <Panel titulo="Cómo le va" icono={<Trophy />} className="col-span-12 xl:col-span-6">
      <div className="grid text-[13px]">
        {fila("A las 24 horas", m.a_24h)}
        {fila("A los 7 días", m.a_7d)}
        <div className="flex justify-between gap-3 py-1.5 text-texto-2"><span>Propuestas / aplicadas</span><span className="num">{m.propuestas} / {m.aplicadas}</span></div>
        <div className="flex justify-between gap-3 py-1.5 text-texto-2"><span>Gasto este mes</span><span className="num">{dinero(ag.gasto_mes)} de {dinero(ag.tope_mes, { decimales: 0 })}</span></div>
      </div>
      <p className="mt-2 text-xs leading-relaxed text-texto-3">Cada propuesta con dirección se puntúa sola: cuánto se movió el precio a su favor. Con menos de 30, casi todo es azar.</p>
    </Panel>
  );
}

function Cuaderno({ ag }: { ag: TAgente }) {
  const c = ag.cuaderno;
  return (
    <Panel titulo="Su cuaderno" icono={<BookOpen />} className="col-span-12 xl:col-span-6">
      <div className="grid gap-3 text-[13px]">
        <div>
          <p className="mb-1 font-semibold text-texto">Lecciones {c.lecciones_utc && <span className="text-xs font-normal text-texto-3">· {momento(c.lecciones_utc)}</span>}</p>
          <p className="whitespace-pre-line leading-relaxed text-texto-2">{c.lecciones || "Ninguna todavía: solo las escribe en el repaso de los domingos, y con 30 propuestas puntuadas detrás."}</p>
        </div>
        <div>
          <p className="mb-1 font-semibold text-texto">Hipótesis</p>
          <p className="whitespace-pre-line leading-relaxed text-texto-2">{c.hipotesis || "Ninguna todavía."}</p>
        </div>
      </div>
    </Panel>
  );
}

export function Agente() {
  const q = useAgente(true);
  const ag = q.data;
  if (!ag) return <Vacio>{q.isError ? "No se pudo leer el agente." : "Cargando el agente…"}</Vacio>;
  const ideas = ag.propuestas.filter((p) => p.tipo === "idea");
  const resto = ag.propuestas.filter((p) => p.tipo !== "idea");
  return (
    <div className="grid grid-cols-12 items-start gap-3 sm:gap-4">
      <Cabecera ag={ag} />
      <Panel titulo="Propuestas" icono={<ListChecks />} className="col-span-12" cuerpo="p-0">
        {resto.length ? <ul className="divide-y divide-borde/70">{resto.map((p) => <Propuesta key={p.id} p={p} />)}</ul>
          : <p className="px-4 py-3 text-[13px] text-texto-2">Ninguna por ahora. No proponer también es una respuesta.</p>}
      </Panel>
      <Marcador ag={ag} />
      <Cuaderno ag={ag} />
      <Panel titulo="Ideas para mejorar a Jorge" icono={<Lightbulb />} className="col-span-12" cuerpo="p-0">
        {ideas.length ? <ul className="divide-y divide-borde/70">{ideas.map((p) => <Propuesta key={p.id} p={p} />)}</ul>
          : <p className="px-4 py-3 text-[13px] text-texto-2">Ninguna todavía.</p>}
        <p className={cx("border-t border-borde px-4 py-3 text-xs leading-relaxed text-texto-3")}>
          Una idea no entra en el bot porque suene bien: se diseña con datos de antes de 2024 y se prueba una sola vez con los de después. Si pasa, te la presento con los números.
        </p>
      </Panel>
    </div>
  );
}
