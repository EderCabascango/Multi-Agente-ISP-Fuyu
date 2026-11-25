"""A1 · Asistente interno del ERP: chat para el personal del ISP con datos del ERP y documentos (RAG), según su rol.

Versión 1: solo lectura. Cada herramienta exige un permiso del usuario del ERP; sin él ni siquiera se le ofrece al modelo.
"""

from fuyu.agentes.asistente import rutas
from fuyu.agentes.modulo import ModuloAgente

modulo = ModuloAgente(nombre="asistente", descripcion="Asistente interno con datos del ERP y documentos",
                      routers=[rutas.router])
