"""A2 · Agente de pagos: consulta de deuda y validación de comprobantes de pago recibidos por WhatsApp.

Versión 1: nunca aprueba un pago. Lee el comprobante, puntúa el riesgo y lo deja pendiente para cobranza.
"""

from fuyu.agentes.modulo import ModuloAgente

modulo = ModuloAgente(nombre="pagos", descripcion="Deuda y validación de comprobantes de pago")
