"""Redacción de datos personales antes de guardar la auditoría de herramientas.

La auditoría debe decir QUÉ se hizo (qué herramienta, con qué resultado) sin convertirse en una segunda copia de datos
sensibles. Cédulas, RUC, cuentas bancarias, tarjetas y teléfonos se enmascaran dejando visibles solo los últimos 4 dígitos.
Los datos reales están en el ERP del ISP, que es su dueño.
"""

import re
from typing import Any

# Cualquier secuencia de 8 o más dígitos seguidos: cédula (10), RUC (13), cuenta bancaria (8-20), tarjeta (13-19), teléfono.
_LARGA = re.compile(r"\d{8,}")
# Tarjeta escrita en grupos: 4111 1111 1111 1111 / 4111-1111-1111-1111 (la fecha 2026-11-11 no coincide: grupos de 4-2-2).
_TARJETA = re.compile(r"\b\d{4}(?:[ -]\d{4}){2,3}(?:[ -]\d{1,4})?\b")
# Campos que son identificadores personales aunque el valor no tenga tantos dígitos (p. ej. una cuenta enmascarada a medias).
_CAMPOS = {"cedula", "ruc", "cuenta", "cuenta_destino", "numero_cuenta", "tarjeta", "numero_tarjeta", "documento"}
VISIBLES = 4


def _enmascarar(texto: str) -> str:
    """Reemplaza por «*» todos los dígitos salvo los últimos 4; separadores y letras se conservan."""
    digitos = [i for i, c in enumerate(texto) if c.isdigit()]
    if "*" in texto and len(digitos) <= VISIBLES:  # ya estaba enmascarado: redactar dos veces da lo mismo que una
        return texto
    ocultar = set(digitos[:-VISIBLES]) if len(digitos) > VISIBLES else set(digitos)
    return "".join("*" if i in ocultar else c for i, c in enumerate(texto))


def redactar_texto(texto: str) -> str:
    texto = _TARJETA.sub(lambda m: _enmascarar(m.group()), texto)
    return _LARGA.sub(lambda m: _enmascarar(m.group()), texto)


def redactar(valor: Any, campo: str | None = None) -> Any:
    """Devuelve una copia del valor (dict/lista/texto/número) con los datos personales enmascarados."""
    if isinstance(valor, dict):
        return {k: redactar(v, str(k).lower()) for k, v in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [redactar(v, campo) for v in valor]
    if isinstance(valor, bool) or valor is None:
        return valor
    if isinstance(valor, (int, float)):  # un número solo es personal si es largo o el campo lo dice
        return _enmascarar(str(valor)) if campo in _CAMPOS or len(str(abs(int(valor)))) >= 8 else valor
    if isinstance(valor, str):
        if campo in _CAMPOS:
            return _enmascarar(valor) if any(c.isdigit() for c in valor) else valor
        return redactar_texto(valor)
    return valor
