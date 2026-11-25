"use strict";
// Todo el texto que viene de la API se inserta con textContent: nunca como HTML.
const $ = (id) => document.getElementById(id);
const el = (tag, texto, clase) => { const e = document.createElement(tag); if (texto != null) e.textContent = texto; if (clase) e.className = clase; return e; };
let clave = null;
try { clave = sessionStorage.getItem("clave"); } catch (e) { /* sin almacenamiento: se pedirá cada vez */ }

function aviso(texto, error) { const a = $("aviso"); a.textContent = texto || ""; a.hidden = !texto; a.className = error ? "error" : ""; }

async function api(ruta, opciones = {}) {
  const r = await fetch(ruta, { ...opciones, headers: { "X-API-Key": clave, ...(opciones.headers || {}) } });
  if (r.status === 401) { salir("La clave no es válida."); throw new Error("401"); }
  if (!r.ok) { let d = ""; try { d = (await r.json()).detail; } catch (e) {} throw new Error(d || ("Error " + r.status)); }
  return r.status === 204 ? null : r.json();
}

function mostrar(vista) {
  document.querySelectorAll(".vista").forEach((s) => (s.hidden = s.id !== vista));
  document.querySelectorAll("nav button[data-vista]").forEach((b) => b.classList.toggle("activa", b.dataset.vista === vista));
  aviso("");
  ({ resumen: cargarResumen, conversaciones: cargarConversaciones, conocimiento: cargarDocumentos })[vista]().catch((e) => e.message !== "401" && aviso(e.message, true));
}

function entrar() { $("acceso").hidden = true; $("nav").hidden = false; mostrar("resumen"); }
function salir(msg) {
  clave = null; try { sessionStorage.removeItem("clave"); } catch (e) {}
  document.querySelectorAll(".vista").forEach((s) => (s.hidden = true));
  $("nav").hidden = true; $("acceso").hidden = false; aviso(msg || "", !!msg);
}

const pct = (x) => (x == null ? "—" : (x * 100).toFixed(1) + " %");
const fecha = (iso) => (iso ? new Date(iso).toLocaleString("es-EC") : "—");

async function cargarResumen() {
  const m = await api("/metricas?dias=" + $("dias").value);
  const t = [
    ["Conversaciones activas", m.conversaciones.activas], ["Nuevas", m.conversaciones.nuevas],
    ["Esperando a una persona", m.conversaciones.esperando_a_una_persona], ["Tasa de escalamiento", pct(m.conversaciones.tasa_escalamiento)],
    ["Mensajes recibidos", m.mensajes.entrantes], ["Mensajes enviados", m.mensajes.salientes],
    ["Pagos registrados por el bot", m.pagos.registrados_por_el_bot], ["Comprobantes bloqueados", m.pagos.comprobantes_bloqueados],
    ["Prospectos", m.ventas.prospectos], ["Órdenes de instalación", m.ventas.ordenes], ["Conversión de ventas", pct(m.ventas.conversion)],
    ["Consultas del asistente", m.asistente.consultas], ["Errores de herramientas", pct(m.herramientas.tasa_error)],
    ["Tokens del mes", m.uso_llm.tokens.toLocaleString("es-EC")],
    ["Límite de tokens usado", m.uso_llm.limite_tokens_mes ? pct(m.uso_llm.porcentaje_del_limite) : "sin límite"],
  ];
  const cont = $("tarjetas"); cont.replaceChildren();
  for (const [nombre, valor] of t) { const c = el("div", null, "tarjeta"); c.append(el("b", String(valor)), el("span", nombre)); cont.append(c); }
  const cuerpo = $("tabla-herramientas").tBodies[0]; cuerpo.replaceChildren();
  for (const [h, v] of Object.entries(m.herramientas.por_herramienta).sort()) {
    const f = el("tr"); for (const x of [h, v.ok || 0, v.error || 0, v.denegado || 0]) f.append(el("td", String(x))); cuerpo.append(f);
  }
}

async function cargarConversaciones() {
  const lista = await api("/conversaciones/humano");
  const cuerpo = $("tabla-conv").tBodies[0]; cuerpo.replaceChildren();
  $("vacio-conv").hidden = lista.length > 0; $("tabla-conv").hidden = lista.length === 0;
  for (const c of lista) {
    const f = el("tr");
    f.append(el("td", c.telefono), el("td", c.nombre || "—"), el("td", c.motivo || "—", "motivo"), el("td", fecha(c.desde)));
    const b = el("button", "Devolver al bot", "secundario");
    b.onclick = async () => { b.disabled = true; try { await api("/conversaciones/" + c.contacto_id + "/liberar", { method: "POST" }); await cargarConversaciones(); } catch (e) { aviso(e.message, true); b.disabled = false; } };
    const td = el("td"); td.append(b); f.append(td); cuerpo.append(f);
  }
}

async function cargarDocumentos() {
  const lista = await api("/documentos");
  const cuerpo = $("tabla-docs").tBodies[0]; cuerpo.replaceChildren();
  for (const d of lista) {
    const f = el("tr");
    for (const x of [d.nombre, "v" + d.version, d.tipo, d.fragmentos, fecha(d.creado)]) f.append(el("td", String(x)));
    const b = el("button", "Desactivar", "secundario");
    b.onclick = async () => { if (!confirm("¿Dejar de usar «" + d.nombre + "» en las respuestas?")) return; try { await api("/documentos/" + d.id, { method: "DELETE" }); await cargarDocumentos(); } catch (e) { aviso(e.message, true); } };
    const td = el("td"); td.append(b); f.append(td); cuerpo.append(f);
  }
}

$("form-acceso").onsubmit = async (e) => {
  e.preventDefault(); clave = $("clave").value.trim(); $("clave").value = "";
  try { await api("/conversaciones/humano"); try { sessionStorage.setItem("clave", clave); } catch (x) {} entrar(); } catch (x) { if (x.message !== "401") aviso(x.message, true); }
};
$("form-doc").onsubmit = async (e) => {
  e.preventDefault(); const datos = new FormData(); datos.append("archivo", $("archivo").files[0]);
  try { const r = await api("/documentos", { method: "POST", body: datos }); aviso(r.sin_cambios ? "Ese documento ya estaba cargado." : r.reemplazo ? "Versión nueva cargada; la anterior quedó inactiva." : "Documento cargado."); $("form-doc").reset(); await cargarDocumentos(); } catch (x) { aviso(x.message, true); }
};
$("form-buscar").onsubmit = async (e) => {
  e.preventDefault(); const ul = $("resultados"); ul.replaceChildren();
  try {
    const r = await api("/documentos/buscar?q=" + encodeURIComponent($("pregunta").value));
    if (!r.length) ul.append(el("li", "No se encontró nada relevante: un agente respondería que no tiene esa información."));
    for (const p of r) { const li = el("li", p.texto); li.append(el("small", p.cita + " · similitud " + p.similitud)); ul.append(li); }
  } catch (x) { aviso(x.message, true); }
};
$("dias").onchange = () => cargarResumen().catch((e) => aviso(e.message, true));
$("recargar-conv").onclick = () => cargarConversaciones().catch((e) => aviso(e.message, true));
$("salir").onclick = () => salir();
document.querySelectorAll("nav button[data-vista]").forEach((b) => (b.onclick = () => mostrar(b.dataset.vista)));
if (clave) entrar();
