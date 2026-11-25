"""Normalización de notas de voz antes de transcribirlas.

WhatsApp entrega la nota de voz como OGG/Opus, pero según el teléfono y el origen puede llegar AMR, AAC o 3GPP, que el proveedor de
transcripción no acepta. Con `ffmpeg` disponible todo lo que no sea ya WAV o MP3 se convierte a WAV mono de 16 kHz; sin él se deja
pasar solo lo que el proveedor admite y el resto se rechaza con un error claro (el cliente recibe «escríbamelo»).

`ffmpeg` procesa archivos que manda cualquiera, así que se ejecuta sin red ni archivos locales (`-protocol_whitelist pipe`: un
«audio» que en realidad fuera una lista de reproducción o un `concat` no puede leer nada del servidor), con tope de duración y de tiempo.
"""

import logging
import subprocess
from shutil import which as _which

log = logging.getLogger(__name__)

YA_NORMALIZADOS = {"audio/wav", "audio/x-wav", "audio/wave", "audio/mpeg", "audio/mp3"}
# Lo que el proveedor de transcripción acepta aunque no se convierta (sin ffmpeg es lo único que se puede enviar).
ACEPTADOS_SIN_CONVERTIR = YA_NORMALIZADOS | {"audio/ogg", "audio/webm", "audio/mp4", "audio/m4a", "audio/x-m4a"}
MAX_SEGUNDOS = 300
MAX_SALIDA_BYTES = 20 * 1024 * 1024
TIMEOUT_S = 30


class AudioNoSoportado(Exception):
    """El formato no se puede transcribir y no hay forma de convertirlo."""


def _base(mime: str) -> str:
    return mime.split(";")[0].strip().lower()


def hay_ffmpeg() -> bool:
    return _which("ffmpeg") is not None


def normalizar(contenido: bytes, mime: str, timeout: float = TIMEOUT_S) -> tuple[bytes, str]:
    """Devuelve (audio, mime) listo para el proveedor de transcripción, o lanza AudioNoSoportado."""
    base = _base(mime)
    if base in YA_NORMALIZADOS:
        return contenido, mime
    if not hay_ffmpeg():
        if base in ACEPTADOS_SIN_CONVERTIR:
            return contenido, mime
        raise AudioNoSoportado(f"Formato {base or 'desconocido'} sin ffmpeg para convertirlo")
    try:
        r = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-protocol_whitelist", "pipe",
             "-i", "pipe:0", "-vn", "-t", str(MAX_SEGUNDOS), "-ac", "1", "-ar", "16000", "-f", "wav", "pipe:1"],
            input=contenido, capture_output=True, timeout=timeout, check=False)
    except (subprocess.TimeoutExpired, OSError) as e:
        raise AudioNoSoportado(f"ffmpeg no pudo procesar el audio: {e}") from e
    if r.returncode != 0 or not r.stdout:
        log.warning("ffmpeg falló con un audio %s: %s", base, r.stderr.decode(errors="replace")[:200])
        raise AudioNoSoportado("ffmpeg no pudo convertir el audio")
    if len(r.stdout) > MAX_SALIDA_BYTES:
        raise AudioNoSoportado("El audio convertido es demasiado grande")
    return r.stdout, "audio/wav"
