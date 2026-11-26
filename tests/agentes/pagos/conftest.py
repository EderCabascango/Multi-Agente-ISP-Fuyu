import io
import json
import random
from datetime import datetime, timezone

import pytest
from PIL import Image, ImageDraw

from fuyu.canales.whatsapp.cliente import ClienteSimulado
from fuyu.canales.whatsapp.mensajes import MensajeEntrante
from fuyu.nucleo.config import get_settings
from fuyu.identidad.modelos import Verificacion
from fuyu.nucleo.modelos import Contacto, Tenant
from fuyu.orquestador import Orquestador
from tests.conftest import tenant_id
from tests.orquestador.conftest import erp_mock, isp_completo  # noqa: F401  (fixtures)
from tests.orquestador.fake import ModeloFalso

MARIA, CARLOS = "593982892471", "593993333333"
AHORA = datetime(2026, 11, 11, 15, 0, tzinfo=timezone.utc)  # 10:00 en Ecuador, 11-nov-2026 (el "hoy" del ERP simulado)
CUENTAS = [{"banco": "Banco Pichincha", "cuenta": "2200123456", "titular": "ISP Demo"}]


def imagen_de(semilla: int, formato: str = "JPEG", calidad: int = 90, tamano: int = 240) -> bytes:
    """Una imagen distinta por semilla (rectángulos aleatorios): sirve como 'comprobante' en los tests."""
    azar = random.Random(semilla)
    img = Image.new("RGB", (tamano, tamano), "white")
    d = ImageDraw.Draw(img)
    for _ in range(25):
        x, y = azar.randrange(tamano), azar.randrange(tamano)
        d.rectangle([x, y, x + azar.randrange(10, 90), y + azar.randrange(10, 90)],
                    fill=tuple(azar.randrange(256) for _ in range(3)))
    out = io.BytesIO()
    img.save(out, formato, **({"quality": calidad} if formato == "JPEG" else {}))
    return out.getvalue()


def lectura(**cambios) -> str:
    """Lo que 've' el modelo de visión en el comprobante."""
    datos = {"es_comprobante": True, "legible": True, "banco": "Banco Pichincha", "nro_transaccion": "TX-778899",
             "monto": 70.0, "fecha": "2026-11-10", "cuenta_destino": "****3456", "titular": "ISP Demo", "confianza": 0.95}
    datos.update(cambios)
    return json.dumps(datos)


def imagen_msg(media_id: str = "m1", telefono: str = MARIA, wamid: str | None = None) -> MensajeEntrante:
    return MensajeEntrante(message_id=wamid or f"wamid-{media_id}-{telefono}", telefono=telefono, tipo="image", texto=None,
                           media_id=media_id, recibido=AHORA)


def texto_msg(texto: str, telefono: str = MARIA, wamid: str = "wamid-t") -> MensajeEntrante:
    return MensajeEntrante(message_id=wamid, telefono=telefono, tipo="text", texto=texto, recibido=AHORA)


@pytest.fixture
def wa():
    c = ClienteSimulado()
    c.medios["m1"] = (imagen_de(1), "image/jpeg")
    c.medios["m2"] = (imagen_de(2), "image/jpeg")
    return c


@pytest.fixture
def cuentas(db, isp_completo):  # noqa: F811
    isp_completo.cuentas_pago = CUENTAS
    db.commit()


@pytest.fixture
def chat(db, isp_completo, erp_mock, wa):  # noqa: F811
    """chat(llm).enviar(mensaje) corre el orquestador real con un modelo falso y el ERP simulado."""

    class Chat:
        def __init__(self, llm: ModeloFalso):
            self.llm = llm
            self.orq = Orquestador(llm, fabrica_erp=lambda _t: erp_mock, settings=get_settings(),
                                   fabrica_whatsapp=lambda _t: wa)

        def enviar(self, mensaje: MensajeEntrante) -> list[str]:
            c = db.query(Contacto).filter_by(tenant_id=tenant_id(), telefono=mensaje.telefono).first()
            if c is None:
                c = Contacto(tenant_id=tenant_id(), telefono=mensaje.telefono)
                db.add(c)
                db.commit()
            return [r.texto for r in self.orq.responder(db, db.get(Tenant, tenant_id()), c, mensaje)]

    return Chat


@pytest.fixture
def verificado(db, isp_completo):  # noqa: F811
    """verificado(telefono, cliente_id, fuerte=False): deja a ese contacto ya verificado (cédula y, si se pide, código)."""

    def crear(telefono: str = MARIA, cliente_id: int = 1, *, fuerte: bool = False, relacion: str = "titular") -> Verificacion:
        c = db.query(Contacto).filter_by(tenant_id=tenant_id(), telefono=telefono).first()
        if c is None:
            c = Contacto(tenant_id=tenant_id(), telefono=telefono)
            db.add(c)
            db.commit()
        v = Verificacion(tenant_id=tenant_id(), contacto_id=c.id, cliente_id=cliente_id, relacion=relacion, coincide_numero=True,
                         basica_en=AHORA, fuerte_en=AHORA if fuerte else None, actualizado=AHORA)
        db.add(v)
        db.commit()
        return v

    return crear
