"""Tool Gateway: la única salida de los agentes hacia el ERP.

Cada agente recibe solo las herramientas que necesita (mínimo privilegio), el modelo nunca decide a
qué cliente se refiere una operación (lo fija la plataforma) y cada llamada queda auditada.
"""

from fuyu.gateway.gateway import Contexto, ToolGateway
from fuyu.gateway.herramienta import Resultado

__all__ = ["Contexto", "Resultado", "ToolGateway"]
