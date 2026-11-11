"""Interfaz del bot. En la Fase 2 solo hay eco; en la Fase 3 se reemplaza por el grafo de LangGraph."""

from typing import Protocol

from sqlalchemy.orm import Session

from app.models import Lead
from app.whatsapp.mensajes import Boton, Botones, FilaLista, Lista, MensajeEntrante, Saliente, SeccionLista, Texto

SOLO_TEXTO = "Mi estimado/a, por ahora solo puedo leer mensajes de texto. ¿Me lo podría escribir, por favor? 🙏"


class Bot(Protocol):
    def responder(self, db: Session, lead: Lead, mensaje: MensajeEntrante) -> list[Saliente]: ...


class BotEco:
    """Repite lo que llega. 'botones' y 'lista' devuelven mensajes interactivos de prueba."""

    def responder(self, db: Session, lead: Lead, mensaje: MensajeEntrante) -> list[Saliente]:
        if mensaje.texto is None:
            return [Texto(texto=SOLO_TEXTO)]
        t = mensaje.texto.strip().lower()
        if t == "botones":
            return [
                Botones(
                    texto="Prueba de botones. Elija una opción:",
                    botones=[Boton(id="op_1", titulo="Opción 1"), Boton(id="op_2", titulo="Opción 2"),
                             Boton(id="op_3", titulo="Opción 3")],
                )
            ]
        if t == "lista":
            return [
                Lista(
                    texto="Prueba de lista. Estos serían horarios de ejemplo:",
                    boton="Ver horarios",
                    secciones=[
                        SeccionLista(
                            titulo="Horarios",
                            filas=[FilaLista(id=f"h_{i}", titulo=f"Horario {i}", descripcion="30 minutos")
                                   for i in range(1, 6)],
                        )
                    ],
                )
            ]
        if mensaje.respuesta_id:
            return [Texto(texto=f"Eco: eligió «{mensaje.texto}» (id: {mensaje.respuesta_id})")]
        return [Texto(texto=f"Eco: {mensaje.texto}")]


def get_bot() -> Bot:
    return BotEco()
