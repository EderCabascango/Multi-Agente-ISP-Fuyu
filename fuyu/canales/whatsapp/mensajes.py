"""Mensajes de WhatsApp: entrantes (lo que llega del webhook) y salientes (lo que manda el agente).

Los salientes validan los límites de la Cloud API de Meta, así un error se ve en los tests
y no como un 400 de Meta en producción.
"""

import re
from collections.abc import Iterator
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

from fuyu.nucleo.tiempo import UTC

# ---------- Entrantes ----------


class MensajeEntrante(BaseModel):
    message_id: str
    telefono: str
    tipo: str  # text | interactive | button | image | audio | ...
    texto: str | None = None  # None si es un tipo que el agente no lee (audio...); en una imagen, su pie de foto
    media_id: str | None = None  # imagen o documento: se descarga de Meta con este id
    respuesta_id: str | None = None  # id del botón o de la fila de lista que eligió el cliente
    nombre_perfil: str | None = None  # nombre del perfil de WhatsApp (puede no ser el real)
    recibido: datetime
    phone_number_id: str | None = None  # número de WhatsApp del ISP que recibió el mensaje
    crudo: dict = Field(default_factory=dict, exclude=True)


def extraer_mensajes(payload: dict, phone_number_id: str | None = None) -> Iterator[MensajeEntrante]:
    """Recorre el payload del webhook. Ignora estados (entregado/leído).

    Con phone_number_id solo devuelve los mensajes dirigidos a ese número."""
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            if change.get("field") != "messages":
                continue
            value = change.get("value") or {}
            destino = (value.get("metadata") or {}).get("phone_number_id")
            if phone_number_id and destino and destino != phone_number_id:
                continue
            nombres = {c.get("wa_id"): (c.get("profile") or {}).get("name") for c in value.get("contacts") or []}
            for m in value.get("messages") or []:
                tipo = m.get("type", "desconocido")
                texto = respuesta_id = media_id = None
                if tipo == "text":
                    texto = (m.get("text") or {}).get("body")
                elif tipo == "interactive":
                    i = m.get("interactive") or {}
                    r = i.get("button_reply") or i.get("list_reply") or {}
                    texto, respuesta_id = r.get("title"), r.get("id")
                elif tipo == "button":  # botón de respuesta rápida de una plantilla
                    b = m.get("button") or {}
                    texto, respuesta_id = b.get("text"), b.get("payload")
                elif tipo == "audio":  # nota de voz
                    media_id = (m.get("audio") or {}).get("id")
                elif tipo == "image":
                    img = m.get("image") or {}
                    texto, media_id = img.get("caption"), img.get("id")
                try:
                    recibido = datetime.fromtimestamp(int(m.get("timestamp")), UTC)
                except (TypeError, ValueError):
                    recibido = datetime.now(UTC)
                yield MensajeEntrante(
                    message_id=m["id"],
                    telefono=m["from"],
                    tipo=tipo,
                    texto=texto,
                    respuesta_id=respuesta_id,
                    media_id=media_id,
                    nombre_perfil=nombres.get(m["from"]),
                    recibido=recibido,
                    phone_number_id=destino,
                    crudo=m,
                )


# ---------- Salientes ----------


def formato_whatsapp(texto: str) -> str:
    """Lo que escribe el modelo (Markdown) al formato de WhatsApp: *negrita*, sin encabezados ni enlaces con corchetes."""
    texto = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"*\1*", texto)
    texto = re.sub(r"__(?=\S)(.+?)(?<=\S)__", r"*\1*", texto)
    texto = re.sub(r"^#{1,6}[ \t]+(.+?)[ \t]*$", r"*\1*", texto, flags=re.MULTILINE)
    return re.sub(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)", r"\1: \2", texto)


def _base(telefono: str) -> dict:
    return {"messaging_product": "whatsapp", "recipient_type": "individual", "to": telefono}


class Texto(BaseModel):
    tipo: Literal["texto"] = "texto"
    texto: str = Field(min_length=1, max_length=4096)

    def a_payload(self, telefono: str) -> dict:
        return {**_base(telefono), "type": "text", "text": {"body": self.texto, "preview_url": True}}

    def legible(self) -> str:
        return self.texto


class Boton(BaseModel):
    id: str = Field(min_length=1, max_length=256)
    titulo: str = Field(min_length=1, max_length=20)


class Botones(BaseModel):
    """Botones de respuesta: máximo 3, títulos de hasta 20 caracteres."""

    tipo: Literal["botones"] = "botones"
    texto: str = Field(min_length=1, max_length=1024)
    botones: list[Boton] = Field(min_length=1, max_length=3)

    @model_validator(mode="after")
    def _ids_unicos(self):
        ids = [b.id for b in self.botones]
        if len(set(ids)) != len(ids):
            raise ValueError("Los ids de los botones deben ser únicos")
        titulos = [b.titulo for b in self.botones]
        if len(set(titulos)) != len(titulos):
            raise ValueError("Los títulos de los botones deben ser únicos")
        return self

    def a_payload(self, telefono: str) -> dict:
        return {
            **_base(telefono),
            "type": "interactive",
            "interactive": {
                "type": "button",
                "body": {"text": self.texto},
                "action": {
                    "buttons": [{"type": "reply", "reply": {"id": b.id, "title": b.titulo}} for b in self.botones]
                },
            },
        }

    def legible(self) -> str:
        return self.texto + "\n" + "\n".join(f"  [{b.titulo}]" for b in self.botones)


class FilaLista(BaseModel):
    id: str = Field(min_length=1, max_length=200)
    titulo: str = Field(min_length=1, max_length=24)
    descripcion: str | None = Field(default=None, max_length=72)


class SeccionLista(BaseModel):
    titulo: str | None = Field(default=None, max_length=24)
    filas: list[FilaLista] = Field(min_length=1)


class Lista(BaseModel):
    """Mensaje de lista: hasta 10 filas en total, botón de hasta 20 caracteres."""

    tipo: Literal["lista"] = "lista"
    texto: str = Field(min_length=1, max_length=1024)
    boton: str = Field(min_length=1, max_length=20)
    secciones: list[SeccionLista] = Field(min_length=1, max_length=10)

    @model_validator(mode="after")
    def _limites(self):
        filas = [f for s in self.secciones for f in s.filas]
        if len(filas) > 10:
            raise ValueError("Una lista admite máximo 10 filas en total")
        if len({f.id for f in filas}) != len(filas):
            raise ValueError("Los ids de las filas deben ser únicos")
        if len(self.secciones) > 1 and any(not s.titulo for s in self.secciones):
            raise ValueError("Con varias secciones, cada una necesita título")
        return self

    def a_payload(self, telefono: str) -> dict:
        secciones = []
        for s in self.secciones:
            sec: dict = {"rows": []}
            if s.titulo:
                sec["title"] = s.titulo
            for f in s.filas:
                fila = {"id": f.id, "title": f.titulo}
                if f.descripcion:
                    fila["description"] = f.descripcion
                sec["rows"].append(fila)
            secciones.append(sec)
        return {
            **_base(telefono),
            "type": "interactive",
            "interactive": {
                "type": "list",
                "body": {"text": self.texto},
                "action": {"button": self.boton, "sections": secciones},
            },
        }

    def legible(self) -> str:
        lineas = [self.texto, f"  ≡ {self.boton}"]
        for s in self.secciones:
            if s.titulo:
                lineas.append(f"  {s.titulo}")
            for f in s.filas:
                lineas.append(f"    • {f.titulo}" + (f" — {f.descripcion}" if f.descripcion else ""))
        return "\n".join(lineas)


class Plantilla(BaseModel):
    """Plantilla aprobada en Meta (para escribir fuera de la ventana de 24 h)."""

    tipo: Literal["plantilla"] = "plantilla"
    nombre: str = Field(min_length=1, max_length=512)
    idioma: str = "es"
    parametros: list[str] = Field(default_factory=list)

    def a_payload(self, telefono: str) -> dict:
        plantilla: dict = {"name": self.nombre, "language": {"code": self.idioma}}
        if self.parametros:
            plantilla["components"] = [
                {"type": "body", "parameters": [{"type": "text", "text": p} for p in self.parametros]}
            ]
        return {**_base(telefono), "type": "template", "template": plantilla}

    def legible(self) -> str:
        return f"[plantilla {self.nombre}] " + " | ".join(self.parametros)


Saliente = Annotated[Texto | Botones | Lista | Plantilla, Field(discriminator="tipo")]
