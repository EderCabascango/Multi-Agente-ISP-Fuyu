"""Cifrado de secretos guardados en la base (token de WhatsApp de cada tenant)."""

from cryptography.fernet import Fernet, InvalidToken

from fuyu.nucleo.config import get_settings


class SecretosNoConfigurados(RuntimeError):
    pass


def _fernet() -> Fernet:
    clave = get_settings().clave_secretos
    if not clave:
        raise SecretosNoConfigurados("Falta CLAVE_SECRETOS: no se pueden guardar ni leer secretos de tenants")
    return Fernet(clave.encode())


def cifrar(texto: str) -> str:
    return _fernet().encrypt(texto.encode()).decode()


def descifrar(cifrado: str) -> str:
    try:
        return _fernet().decrypt(cifrado.encode()).decode()
    except InvalidToken as e:
        raise SecretosNoConfigurados("El secreto no se pudo descifrar (¿cambió CLAVE_SECRETOS?)") from e
