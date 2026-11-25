#!/usr/bin/env python
"""Smoke test de la plataforma contra los proveedores REALES (OpenAI/Azure y Langfuse). Solo para staging, a mano.

NO forma parte de la suite (`pytest` solo recorre `tests/`) y gasta créditos reales (centavos): no lo corra en CI sin cuenta de pruebas.

    python scripts/smoke_proveedores.py --audio muestras/nota.ogg --imagen muestras/comprobante.jpg
    python scripts/smoke_proveedores.py --omitir whisper vision          # solo chat, embeddings y Langfuse
    python scripts/smoke_proveedores.py --json > resultado.json --estricto

Lee la configuración del `.env` (la misma que usará la plataforma). Pasos, en orden:
  1. chat      router de intención (modelo pequeño, JSON válido) + modelo grande con herramientas (ida y vuelta completa)
  2. embeddings  dimensión == la columna pgvector (y que 'internet lento' se parezca más a 'conexión lenta' que a una receta)
  3. whisper   transcripción de --audio (pasa por la normalización con ffmpeg si está instalado)
  4. vision    lectura de --imagen como comprobante de pago
  5. langfuse  credenciales válidas, traza de prueba y envío (flush) sin errores

Use SOLO audios e imágenes de prueba, nunca de un cliente real: lo que lean se imprime en pantalla y viaja al proveedor.
Código de salida: 0 todo bien · 1 algún paso falló (con --estricto, también los omitidos) · 2 falta configuración.
"""

import argparse
import json
import math
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
if str(RAIZ) not in sys.path:  # funciona sin `pip install -e .`
    sys.path.insert(0, str(RAIZ))

PASOS = ("chat", "embeddings", "whisper", "vision", "langfuse")
MIME_AUDIO = {".ogg": "audio/ogg", ".opus": "audio/ogg", ".mp3": "audio/mpeg", ".wav": "audio/wav", ".amr": "audio/amr",
              ".aac": "audio/aac", ".m4a": "audio/mp4", ".mp4": "audio/mp4", ".3gp": "audio/3gpp", ".webm": "audio/webm"}


class Omitido(Exception):
    """El paso no se pudo correr (falta un archivo o una opción): no es un fallo del proveedor."""


@dataclass
class Resultado:
    paso: str
    estado: str  # OK | FALLO | OMITIDO
    detalle: str
    ms: int = 0


def correr(paso: str, funcion) -> Resultado:
    inicio = time.monotonic()
    try:
        estado, detalle = "OK", funcion()
    except Omitido as e:
        estado, detalle = "OMITIDO", str(e)
    except Exception as e:  # cualquier error del proveedor es justo lo que se quiere ver
        estado, detalle = "FALLO", f"{type(e).__name__}: {str(e)[:400]}"
    return Resultado(paso, estado, detalle, int((time.monotonic() - inicio) * 1000))


# ---------- 1. Chat y router ----------

def paso_chat(llm, settings) -> str:
    from fuyu.orquestador import intencion
    from fuyu.orquestador.llm import a_formato_openai

    # a) Router: el modelo pequeño debe devolver un JSON que cumpla el esquema de clasificación.
    sistema = intencion.PROMPT.format(isp="ISP de Prueba", contexto="")
    r = llm.completar(tamano="pequeno", json_estricto=True, mensajes=[
        {"role": "system", "content": sistema}, {"role": "user", "content": "Hola, no tengo internet desde ayer en la tarde"}])
    try:
        c = intencion.Clasificacion.model_validate(json.loads(r.texto or ""))
    except ValueError as e:
        raise AssertionError(f"el router no devolvió el JSON esperado: {e}; respuesta: {(r.texto or '')[:160]!r}") from e
    if c.intencion not in ("soporte", "deuda", "humano", "otro"):
        raise AssertionError(f"el router clasificó «sin internet» como {c.intencion!r} (esperado: soporte)")
    tokens = f"{r.tokens_entrada}+{r.tokens_salida} tokens"

    # b) Modelo grande: ida y vuelta completa con una herramienta (tool call -> resultado -> respuesta final).
    herramientas = a_formato_openai([{"name": "consultar_servicio", "description": "Estado del servicio del cliente actual.",
                                      "input_schema": {"type": "object", "properties": {}, "additionalProperties": False}}])
    mensajes = [{"role": "system", "content": "Eres un asistente de un ISP. Para saber el estado del servicio SIEMPRE usa la herramienta."},
                {"role": "user", "content": "¿Cuál es el estado de mi servicio?"}]
    r1 = llm.completar(tamano="grande", mensajes=mensajes, herramientas=herramientas)
    if not r1.herramientas or r1.herramientas[0].nombre != "consultar_servicio":
        raise AssertionError(f"el modelo grande no llamó a la herramienta (respondió: {(r1.texto or '')[:120]!r})")
    if not isinstance(r1.herramientas[0].argumentos, dict) or "_json_invalido" in r1.herramientas[0].argumentos:
        raise AssertionError(f"argumentos de la herramienta inválidos: {r1.herramientas[0].argumentos}")
    mensajes += [r1.como_mensaje(), {"role": "tool", "tool_call_id": r1.herramientas[0].id,
                                     "content": json.dumps({"ok": True, "datos": {"estado": "activo"}})}]
    r2 = llm.completar(tamano="grande", mensajes=mensajes, herramientas=herramientas)
    if not (r2.texto or "").strip():
        raise AssertionError("tras devolverle el resultado de la herramienta, el modelo no produjo respuesta")
    return (f"router→{c.intencion} (confianza {c.confianza:.2f}, {tokens}); herramienta llamada y respuesta final: "
            f"«{r2.texto.strip()[:70]}» ({r1.tokens_entrada + r2.tokens_entrada}+{r1.tokens_salida + r2.tokens_salida} tokens)")


# ---------- 2. Embeddings ----------

def _coseno(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b)) / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


def paso_embeddings(llm, settings) -> str:
    from fuyu.conocimiento.modelos import DIMENSIONES

    v = llm.embeber(["internet lento", "conexión lenta", "receta de ceviche de camarón"])
    if len(v) != 3:
        raise AssertionError(f"se pidieron 3 embeddings y llegaron {len(v)}")
    dim = len(v[0])
    if dim != DIMENSIONES:
        raise AssertionError(f"el modelo {settings.llm_modelo_embeddings!r} devuelve {dim} dimensiones y el esquema (vector({DIMENSIONES})) "
                             f"espera {DIMENSIONES}: use otro modelo o migre la columna fragmentos.embedding")
    cerca, lejos = _coseno(v[0], v[1]), _coseno(v[0], v[2])
    if cerca <= lejos:
        raise AssertionError(f"los embeddings no distinguen significado: sim(internet lento, conexión lenta)={cerca:.2f} "
                             f"no supera a sim(internet lento, ceviche)={lejos:.2f}")
    return f"{dim} dimensiones (= vector({DIMENSIONES}){_dimension_en_la_base()}); similitud relacionados {cerca:.2f} > no relacionados {lejos:.2f}"


def _dimension_en_la_base() -> str:
    """Compara con la columna real de pgvector si la base está accesible (no es motivo de fallo si no lo está)."""
    from sqlalchemy import text

    from fuyu.conocimiento.modelos import DIMENSIONES
    from fuyu.nucleo.db import get_engine

    try:
        with get_engine().connect() as cn:
            en_base = cn.scalar(text("SELECT atttypmod FROM pg_attribute WHERE attrelid = 'fragmentos'::regclass AND attname = 'embedding'"))
    except Exception as e:
        return f"; base no consultada: {type(e).__name__}"
    if en_base is None:
        return "; tabla fragmentos no encontrada (¿migraciones sin aplicar?)"
    if en_base != DIMENSIONES:
        raise AssertionError(f"la columna fragmentos.embedding de la base es vector({en_base}) y el modelo entrega {DIMENSIONES}")
    return f"; columna en la base: vector({en_base})"


# ---------- 3. Whisper ----------

def paso_whisper(llm, settings, ruta: str | None) -> str:
    from fuyu.orquestador import audio

    if not ruta:
        raise Omitido("falta --audio RUTA (una nota de voz de prueba corta)")
    archivo = Path(ruta)
    contenido = archivo.read_bytes()
    mime = MIME_AUDIO.get(archivo.suffix.lower())
    if mime is None:
        raise AssertionError(f"extensión {archivo.suffix!r} desconocida; use una de {sorted(MIME_AUDIO)}")
    aviso = f" (¡supera AUDIO_MAX_BYTES={settings.audio_max_bytes}: en producción se pediría escribir!)" if len(contenido) > settings.audio_max_bytes else ""
    listo, mime_listo = audio.normalizar(contenido, mime)
    texto = (llm.transcribir(listo, mime_listo) or "").strip()
    if not texto:
        raise AssertionError("la transcripción volvió vacía (¿el audio tiene voz?)")
    via = f"ffmpeg {mime}→{mime_listo}" if mime_listo != mime else f"sin conversión ({'ffmpeg no instalado' if not audio.hay_ffmpeg() else mime})"
    return f"{len(contenido)} B, {via}{aviso}: «{texto[:120]}»"


# ---------- 4. Visión ----------

def paso_vision(llm, settings, ruta: str | None) -> str:
    from fuyu.agentes.pagos import comprobante, imagen

    if not ruta:
        raise Omitido("falta --imagen RUTA (un comprobante de pago de PRUEBA)")
    contenido = Path(ruta).read_bytes()
    mime = imagen.validar(contenido)  # lanza ImagenInvalida si no es JPEG/PNG/WebP real
    e = comprobante.extraer(llm, contenido, mime)
    if e.es_comprobante and not e.legible and e.confianza == 0:  # lo que devuelve extraer() cuando el JSON no es válido
        raise AssertionError("el modelo de visión no devolvió un JSON válido para el comprobante")
    if not e.es_comprobante:
        raise AssertionError("el modelo dice que la imagen NO es un comprobante de pago")
    if not e.legible:
        raise AssertionError("el modelo dice que el comprobante es ilegible")
    faltan = e.faltantes
    leido = (f"banco={e.banco!r} nro={e.nro_transaccion!r} monto={e.monto} fecha={e.fecha} destino={e.cuenta_destino!r} "
             f"titular={e.titular!r} confianza={e.confianza:.2f}")
    return leido + (f" — ATENCIÓN: no se leyó {', '.join(faltan)}; con eso el agente pediría los datos por escrito" if faltan else "")


# ---------- 5. Langfuse ----------

def paso_langfuse(settings) -> str:
    from fuyu.orquestador import trazas

    if not settings.langfuse_configurado:
        raise AssertionError("faltan LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY en el .env (son obligatorias en producción)")
    trazas._cliente.cache_clear()  # por si el cliente se creó antes con otra configuración
    cliente = trazas._cliente()
    if not cliente.auth_check():
        raise AssertionError("Langfuse rechazó las credenciales")
    conversacion = f"smoke-{int(time.time())}"
    with trazas.traza(tenant_slug="smoke", contacto_id=0, conversacion=conversacion, entrada="smoke test de proveedores") as registrar:
        registrar({"ok": True})
        id_traza = cliente.get_current_trace_id()
    cliente.flush()  # bloquea hasta enviar; si el servidor rechaza el lote, lo registra en el log
    visto = ""
    try:  # la ingestión es asíncrona: se espera un poco a ver la traza en el servidor
        for _ in range(10):
            try:
                cliente.api.trace.get(id_traza)
                visto = "; la traza ya está visible en el servidor"
                break
            except Exception:
                time.sleep(2)
        else:
            visto = "; la traza aún no aparece en el servidor (la ingestión puede tardar: revísela en la interfaz)"
    except AttributeError:
        visto = "; (esta versión del SDK no permite consultar la traza por API: revísela en la interfaz)"
    url = cliente.get_trace_url(trace_id=id_traza)
    return f"credenciales válidas ({settings.langfuse_host}), traza {id_traza} enviada{visto}" + (f"\n      {url}" if url else "")


# ---------- Orquestación ----------

def construir_llm(settings):
    from fuyu.orquestador import trazas
    from fuyu.orquestador.llm import ModeloOpenAI

    return ModeloOpenAI(settings, trazar=settings.langfuse_configurado and trazas.activas())


def ejecutar(args, settings, llm) -> list[Resultado]:
    pasos = {
        "chat": lambda: paso_chat(llm, settings),
        "embeddings": lambda: paso_embeddings(llm, settings),
        "whisper": lambda: paso_whisper(llm, settings, args.audio),
        "vision": lambda: paso_vision(llm, settings, args.imagen),
        "langfuse": lambda: paso_langfuse(settings),
    }
    return [Resultado(p, "OMITIDO", "pedido con --omitir") if p in args.omitir else correr(p, pasos[p]) for p in PASOS]


def codigo_de_salida(resultados: list[Resultado], estricto: bool) -> int:
    malos = {"FALLO", "OMITIDO"} if estricto else {"FALLO"}
    return 1 if any(r.estado in malos for r in resultados) else 0


def main(argv: list[str] | None = None, llm=None, settings=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--audio", help="nota de voz de prueba (ogg, opus, mp3, wav, amr, aac, m4a, 3gp)")
    ap.add_argument("--imagen", help="comprobante de pago de PRUEBA (jpg, png, webp)")
    ap.add_argument("--omitir", nargs="*", default=[], choices=PASOS, metavar="PASO", help=f"pasos a saltar: {', '.join(PASOS)}")
    ap.add_argument("--estricto", action="store_true", help="un paso omitido cuenta como fallo")
    ap.add_argument("--json", action="store_true", help="imprime el resultado como JSON")
    args = ap.parse_args(argv)

    if settings is None:
        try:
            from fuyu.nucleo.config import get_settings
            settings = get_settings()
        except Exception as e:
            print(f"No se pudo cargar la configuración (.env): {e}", file=sys.stderr)
            return 2
    if llm is None:
        if not settings.llm_configurado:
            print("Falta OPENAI_API_KEY en el .env: no hay proveedor contra el cual probar.", file=sys.stderr)
            return 2
        llm = construir_llm(settings)

    if not args.json:
        destino = settings.azure_openai_endpoint or settings.openai_base_url or "api.openai.com"
        print(f"Proveedor: {destino} · modelos: {settings.llm_modelo_pequeno} / {settings.llm_modelo_grande} · "
              f"embeddings: {settings.llm_modelo_embeddings} · voz: {settings.llm_modelo_transcripcion}\n")
    resultados = ejecutar(args, settings, llm)
    if args.json:
        print(json.dumps([asdict(r) for r in resultados], ensure_ascii=False, indent=2))
    else:
        for r in resultados:
            print(f"[{r.estado:8}] {r.paso:10} {r.ms:>6} ms  {r.detalle}")
        malos = [r.paso for r in resultados if r.estado == "FALLO"]
        print("\n" + ("TODO OK" if not malos else f"FALLARON: {', '.join(malos)}"))
    return codigo_de_salida(resultados, args.estricto)


if __name__ == "__main__":
    sys.exit(main())
