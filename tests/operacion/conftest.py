import pytest

from fuyu.identidad.modelos import Verificacion
from fuyu.nucleo.config import get_settings
from fuyu.nucleo.modelos import Contacto, Tenant
from fuyu.orquestador import Orquestador
from fuyu.orquestador.limites import Limitador
from tests.agentes.pagos.conftest import AHORA, MARIA, texto_msg, wa  # noqa: F401  (fixtures y ayudas)
from tests.conftest import tenant_id
from tests.orquestador.conftest import erp_mock, isp_completo  # noqa: F401
from tests.orquestador.fake import ModeloFalso


@pytest.fixture
def operar(db, isp_completo, erp_mock, wa):  # noqa: F811
    """operar(llm, **opciones) -> objeto con .enviar(texto, telefono=MARIA): el orquestador real, con la privacidad activa."""

    class Op:
        def __init__(self, llm: ModeloFalso, privacidad: bool = True, limitador: Limitador | None = None):
            ajustes = get_settings().model_copy(update={"aviso_privacidad_activo": privacidad})
            self.orq = Orquestador(llm, fabrica_erp=lambda _t: erp_mock, settings=ajustes, fabrica_whatsapp=lambda _t: wa,
                                   limitador=limitador)

        def contacto(self, telefono=MARIA) -> Contacto:
            c = db.query(Contacto).filter_by(tenant_id=tenant_id(), telefono=telefono).first()
            if c is None:
                c = Contacto(tenant_id=tenant_id(), telefono=telefono)
                db.add(c)
                db.commit()
            return c

        def verificar(self, telefono=MARIA, cliente_id: int = 1, *, fuerte: bool = True) -> None:
            """Deja a ese número verificado (cédula y, por defecto, también el código), como si ya hubiera pasado por ahí."""
            c = self.contacto(telefono)
            db.add(Verificacion(tenant_id=tenant_id(), contacto_id=c.id, cliente_id=cliente_id, relacion="hijo",
                                nombre_declarado="Diego", coincide_numero=False, basica_en=AHORA,
                                fuerte_en=AHORA if fuerte else None, actualizado=AHORA))
            db.commit()

        def enviar(self, texto: str, telefono=MARIA, wamid="w") -> list[str]:
            db.expire_all()
            r = self.orq.responder(db, db.get(Tenant, tenant_id()), self.contacto(telefono), texto_msg(texto, telefono, wamid))
            return [x.texto for x in r]

    return Op
