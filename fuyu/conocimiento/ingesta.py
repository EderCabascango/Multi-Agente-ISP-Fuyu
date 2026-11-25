"""Ingesta: extraer el texto, partirlo en fragmentos, calcular embeddings y guardar una versión nueva del documento."""

import hashlib
import io
import re
from collections.abc import Callable
from dataclasses import dataclass

from pypdf import PdfReader
from pypdf.errors import PyPdfError
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from fuyu.conocimiento.modelos import Documento, Fragmento
from fuyu.nucleo.modelos import Tenant

TAM_FRAGMENTO = 900  # caracteres
SOLAPE = 150
LOTE_EMBEDDINGS = 64
Embeber = Callable[[list[str]], list[list[float]]]


class DocumentoInvalido(Exception):
    pass


@dataclass
class Resultado:
    documento: Documento
    reemplazo: bool  # True si desactivó una versión anterior
    sin_cambios: bool  # True si era idéntico a la versión activa y no se hizo nada


def tipo_de(nombre: str) -> str:
    ext = nombre.rsplit(".", 1)[-1].lower() if "." in nombre else ""
    if ext not in ("pdf", "md", "txt"):
        raise DocumentoInvalido("Solo se admiten archivos PDF, MD o TXT")
    return ext


def extraer(tipo: str, contenido: bytes) -> list[tuple[int | None, str]]:
    """[(página, texto)]; los formatos de texto plano no tienen páginas (None)."""
    if tipo == "pdf":
        try:
            lector = PdfReader(io.BytesIO(contenido))
            paginas = [(i + 1, (p.extract_text() or "").strip()) for i, p in enumerate(lector.pages)]
        except (PyPdfError, ValueError, OSError, KeyError) as e:
            raise DocumentoInvalido("No se pudo leer el PDF") from e
    else:
        paginas = [(None, contenido.decode("utf-8", errors="replace").strip())]
    paginas = [(n, t) for n, t in paginas if t]
    if not paginas:
        raise DocumentoInvalido("El documento no tiene texto (¿es un PDF escaneado? Hay que pasarlo por OCR antes)")
    return paginas


def trocear(paginas: list[tuple[int | None, str]]) -> list[tuple[int | None, str]]:
    """Fragmentos de ~900 caracteres que respetan párrafos y comparten un poco de contexto con el anterior."""
    salida: list[tuple[int | None, str]] = []
    for pagina, texto in paginas:
        actual = ""
        for parrafo in re.split(r"\n\s*\n", texto):
            parrafo = " ".join(parrafo.split())
            while len(parrafo) > TAM_FRAGMENTO:  # un párrafo enorme se corta en oraciones/espacios
                corte = parrafo.rfind(". ", 0, TAM_FRAGMENTO)
                corte = corte + 1 if corte > TAM_FRAGMENTO // 2 else parrafo.rfind(" ", 0, TAM_FRAGMENTO)
                corte = corte if corte > 0 else TAM_FRAGMENTO
                if actual:
                    salida.append((pagina, actual))
                    actual = ""
                salida.append((pagina, parrafo[:corte].strip()))
                parrafo = parrafo[max(corte - SOLAPE, 1):].strip() if len(parrafo) > corte else ""
            if len(actual) + len(parrafo) + 1 > TAM_FRAGMENTO and actual:
                salida.append((pagina, actual))
                actual = actual[-SOLAPE:].split(" ", 1)[-1] + " " + parrafo
            else:
                actual = f"{actual}\n{parrafo}".strip()
        if actual:
            salida.append((pagina, actual))
    return [(p, t) for p, t in salida if t.strip()]


def ingestar(db: Session, tenant: Tenant, nombre: str, contenido: bytes, embeber: Embeber, max_bytes: int) -> Resultado:
    nombre = nombre.strip()[:200]
    if not nombre:
        raise DocumentoInvalido("Falta el nombre del documento")
    if len(contenido) > max_bytes:
        raise DocumentoInvalido(f"El documento supera {max_bytes // 1_000_000} MB")
    tipo = tipo_de(nombre)
    huella = hashlib.sha256(contenido).hexdigest()

    activa = db.scalar(select(Documento).where(Documento.tenant_id == tenant.id, Documento.nombre == nombre,
                                               Documento.activo.is_(True)))
    if activa is not None and activa.hash_contenido == huella:
        return Resultado(activa, reemplazo=False, sin_cambios=True)

    paginas = extraer(tipo, contenido)
    fragmentos = trocear(paginas)
    vectores: list[list[float]] = []
    for i in range(0, len(fragmentos), LOTE_EMBEDDINGS):  # si el proveedor falla aquí, no se tocó nada en la base
        vectores += embeber([t for _, t in fragmentos[i:i + LOTE_EMBEDDINGS]])

    version = (db.scalar(select(func.max(Documento.version)).where(Documento.tenant_id == tenant.id,
                                                                     Documento.nombre == nombre)) or 0) + 1
    doc = Documento(tenant_id=tenant.id, nombre=nombre, version=version, tipo=tipo, hash_contenido=huella,
                    paginas=len(paginas) if tipo == "pdf" else None, fragmentos=len(fragmentos))
    db.add(doc)
    db.flush()
    db.add_all(Fragmento(tenant_id=tenant.id, documento_id=doc.id, pagina=p, orden=i, texto=t, embedding=v)
               for i, ((p, t), v) in enumerate(zip(fragmentos, vectores)))
    # Una sola transacción: o queda la versión nueva activa y la vieja desactivada, o nada cambia.
    if activa is not None:
        db.execute(update(Documento).where(Documento.id == activa.id).values(activo=False, desactivado=func.now()))
    db.commit()
    return Resultado(doc, reemplazo=activa is not None, sin_cambios=False)
