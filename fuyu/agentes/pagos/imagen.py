"""Imágenes de comprobantes: validación y hash perceptual."""

import io

from PIL import Image, UnidentifiedImageError

FORMATOS = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
MAX_PIXELES = 40_000_000
# Dos imágenes con hashes a esta distancia (de 64 bits) o menos son la misma captura recomprimida o recortada un poco.
UMBRAL_SIMILAR = 6


class ImagenInvalida(Exception):
    pass


def validar(contenido: bytes) -> str:
    """Devuelve el tipo MIME real (no el que declara el cliente) o lanza ImagenInvalida."""
    try:
        with Image.open(io.BytesIO(contenido)) as img:
            if img.format not in FORMATOS:
                raise ImagenInvalida(f"Formato no admitido: {img.format}")
            if img.width * img.height > MAX_PIXELES:
                raise ImagenInvalida("La imagen es demasiado grande")
            img.verify()
            return FORMATOS[img.format]
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as e:
        raise ImagenInvalida("No es una imagen válida") from e


def hash_perceptual(contenido: bytes) -> str:
    """dHash de 64 bits en hexadecimal: sobrevive a recompresión y a pequeños recortes, no a cambiar la imagen."""
    with Image.open(io.BytesIO(contenido)) as img:
        gris = img.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    px = list(gris.tobytes())
    bits = 0
    for fila in range(8):
        for col in range(8):
            bits = (bits << 1) | (px[fila * 9 + col] > px[fila * 9 + col + 1])
    return f"{bits:016x}"


def distancia(a: str, b: str) -> int:
    return (int(a, 16) ^ int(b, 16)).bit_count()
