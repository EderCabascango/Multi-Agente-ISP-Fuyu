"""Teléfonos en un solo formato, igual al que manda WhatsApp: 593XXXXXXXXX (sin '+' ni 0 inicial)."""

import re

from fuyu.nucleo.config import get_settings


class TelefonoInvalido(ValueError):
    pass


def normalizar_telefono(valor: str, pais: str | None = None) -> str:
    """'0982892471', '+593 98 289 2471', '593-98-289-2471', '982892471' -> '593982892471'.

    Un número con '+' o '00' delante se toma como internacional y solo se le quitan los
    separadores. Sin prefijo, se asume un número del país del negocio.
    """
    pais = pais or get_settings().pais_telefono
    s = (valor or "").strip()
    internacional = s.startswith("+") or s.startswith("00")
    digitos = re.sub(r"\D", "", s)
    if s.startswith("00"):
        digitos = digitos[2:]

    if not internacional:
        if digitos.startswith("0"):
            # Formato nacional: 09XXXXXXXX (celular) o 0[2-7]XXXXXXX (fijo).
            digitos = pais + digitos[1:]
        elif len(digitos) == 9 and digitos.startswith("9") and pais == "593":
            # Celular ecuatoriano sin el 0: 98XXXXXXX.
            digitos = pais + digitos

    # '+593 098...' (código de país y además el 0 nacional)
    if digitos.startswith(pais + "0"):
        digitos = pais + digitos[len(pais) + 1:]

    if not 8 <= len(digitos) <= 15:
        raise TelefonoInvalido(f"Número de teléfono inválido: {valor!r}")
    if pais == "593" and digitos.startswith("593"):
        largo_esperado = 12 if digitos[3] == "9" else 11  # celular 593 9XXXXXXXX, fijo 593 XXXXXXXX
        if len(digitos) != largo_esperado:
            raise TelefonoInvalido(f"Número de teléfono inválido: {valor!r}")
    return digitos
