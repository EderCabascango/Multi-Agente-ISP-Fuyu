"""Niveles de verificación de quien escribe y código de un solo uso.

Tres niveles (el número de WhatsApp NO es la identidad):
  - ninguno: solo información pública.
  - básica: dio la cédula del cliente. Puede registrar un pago o abrir un ticket; nunca ve saldos ni deudas.
  - fuerte: además confirmó un código enviado por WhatsApp al número registrado del cliente en el ERP.

Todo es código determinista: el modelo solo conversa; no decide quién es quién.
"""

import hashlib
import hmac
import logging
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from fuyu.canales.whatsapp.cliente import ClienteWhatsApp, ErrorWhatsApp
from fuyu.canales.whatsapp.mensajes import Texto
from fuyu.erp.cliente import ClienteErp
from fuyu.erp.contrato import ClienteResumen
from fuyu.identidad.modelos import Verificacion
from fuyu.nucleo.config import Settings
from fuyu.nucleo.contactos import buscar_contacto
from fuyu.nucleo.modelos import Contacto, Tenant
from fuyu.nucleo.telefonos import TelefonoInvalido, normalizar_telefono

log = logging.getLogger(__name__)

NINGUNO, NUMERO, BASICA, FUERTE = "ninguno", "numero", "basica", "fuerte"
ORDEN = {NINGUNO: 0, NUMERO: 1, BASICA: 2, FUERTE: 3}
VENTANA_WHATSAPP = timedelta(hours=24)
ESPERA_ENTRE_CODIGOS = timedelta(seconds=60)

_SOLO_DIGITOS = re.compile(r"\D")


def alcanza(nivel: str, minimo: str | None) -> bool:
    return minimo is None or ORDEN.get(nivel, 0) >= ORDEN[minimo]


def normalizar_cedula(valor: str | None) -> str | None:
    """Cédula (10 dígitos) o RUC (13). El ERP es quien decide si existe: aquí solo se descarta lo que no tiene forma de documento."""
    digitos = _SOLO_DIGITOS.sub("", valor or "")
    return digitos if len(digitos) in (10, 13) else None


def primer_nombre(nombre: str) -> str:
    """Al verificarse se le dice solo el nombre de pila (para confirmar con quién habla), nunca el nombre completo."""
    partes = nombre.split()
    return partes[0].capitalize() if partes else ""


# ---------- Nivel vigente ----------

def nivel_de(v: Verificacion | None, ahora: datetime, s: Settings) -> str:
    if v is None:
        return NINGUNO
    if v.fuerte_en and ahora - v.fuerte_en <= timedelta(minutes=s.verif_vigencia_fuerte_min):
        return FUERTE
    if v.basica_en and ahora - v.basica_en <= timedelta(hours=s.verif_vigencia_basica_horas):
        return BASICA
    if v.numero_en and ahora - v.numero_en <= timedelta(hours=s.verif_vigencia_basica_horas):
        return NUMERO
    return NINGUNO


def vigente(db: Session, tenant_id: int, contacto_id: int, ahora: datetime, s: Settings) -> tuple[Verificacion | None, str]:
    """La verificación vigente MÁS RECIENTE de este contacto, y su nivel: se actúa sobre el cliente del que se habla ahora
    (quien paga por su papá y luego por sí mismo vuelve a dar su cédula, y esa pasa a ser la más reciente)."""
    filas = db.scalars(select(Verificacion).where(Verificacion.tenant_id == tenant_id, Verificacion.contacto_id == contacto_id)
                       .order_by(Verificacion.actualizado.desc(), Verificacion.id.desc())).all()
    for v in filas:
        nivel = nivel_de(v, ahora, s)
        if nivel != NINGUNO:
            return v, nivel
    return None, NINGUNO


def por_numero(db: Session, tenant: Tenant, contacto: Contacto, erp: ClienteErp, *, ahora: datetime, s: Settings
               ) -> Verificacion | None:
    """Si el número que escribe es el registrado de UN solo cliente, lo trata como posible titular (nivel «numero»).

    No da acceso a ningún dato: solo evita pedir la cédula para registrar un pago o abrir un ticket. Si hay varios clientes con
    ese número, ninguno, o el ERP no responde, no se asume nada y se pedirá la cédula."""
    try:
        clientes = erp.buscar_clientes(telefono=contacto.telefono)
    except Exception:
        log.warning("No se pudo buscar al cliente por teléfono", exc_info=True)
        return None
    if len(clientes) != 1:
        return None
    cliente = clientes[0]
    v = db.scalar(select(Verificacion).where(Verificacion.tenant_id == tenant.id, Verificacion.contacto_id == contacto.id,
                                             Verificacion.cliente_id == cliente.id))
    if v is None:
        v = Verificacion(tenant_id=tenant.id, contacto_id=contacto.id, cliente_id=cliente.id)
        db.add(v)
    v.coincide_numero = True
    v.relacion = v.relacion or "titular"
    v.numero_en = ahora
    v.actualizado = ahora
    db.commit()
    return v


# ---------- Cédula ----------

def bloqueado(contacto: Contacto, ahora: datetime) -> bool:
    return contacto.verif_bloqueado_hasta is not None and ahora < contacto.verif_bloqueado_hasta


def _fallo(db: Session, contacto: Contacto, ahora: datetime, s: Settings) -> None:
    """Un intento fallido; al llegar al tope se bloquea el número un rato (frena la enumeración de clientes)."""
    contacto.verif_fallos += 1
    if contacto.verif_fallos >= s.verif_max_fallos_cedula:
        contacto.verif_bloqueado_hasta = ahora + timedelta(minutes=s.verif_bloqueo_min)
        contacto.verif_fallos = 0
        log.warning("Número bloqueado por intentos de verificación fallidos (contacto %s)", contacto.id)
    db.commit()


@dataclass
class ResultadoCedula:
    estado: Literal["verificado", "no_verificado", "bloqueado"]
    cliente: ClienteResumen | None = None
    verificacion: Verificacion | None = None


def _telefonos(cliente: ClienteResumen) -> list[str]:
    out = []
    for t in cliente.telefonos:
        try:
            out.append(normalizar_telefono(t))
        except TelefonoInvalido:
            continue
    return out


def verificar_cedula(
    db: Session, tenant: Tenant, contacto: Contacto, erp: ClienteErp, cedula: str, *, ahora: datetime, s: Settings,
    quien: str | None = None, relacion: str | None = None,
) -> ResultadoCedula:
    """Nivel básico. Una cédula que no existe, que no tiene forma de documento o que coincide con varios clientes da
    exactamente la misma respuesta: no se revela si el cliente existe."""
    if bloqueado(contacto, ahora):
        return ResultadoCedula("bloqueado")
    numero = normalizar_cedula(cedula)
    clientes = erp.buscar_clientes(cedula=numero) if numero else []
    if len(clientes) != 1:
        _fallo(db, contacto, ahora, s)
        return ResultadoCedula("no_verificado")
    cliente = clientes[0]
    contacto.verif_fallos = 0
    coincide = contacto.telefono in _telefonos(cliente)

    v = db.scalar(select(Verificacion).where(Verificacion.tenant_id == tenant.id, Verificacion.contacto_id == contacto.id,
                                             Verificacion.cliente_id == cliente.id))
    if v is None:
        v = Verificacion(tenant_id=tenant.id, contacto_id=contacto.id, cliente_id=cliente.id)
        db.add(v)
    v.nombre_declarado = (quien or v.nombre_declarado or "")[:120] or None
    v.relacion = (relacion or v.relacion or ("titular" if coincide else ""))[:60] or None
    v.coincide_numero = coincide
    v.basica_en = ahora
    v.actualizado = ahora
    db.commit()
    return ResultadoCedula("verificado", cliente, v)


# ---------- Código de un solo uso ----------

def _hash(v: Verificacion, codigo: str) -> str:
    return hashlib.sha256(f"{v.id}:{v.cliente_id}:{codigo}".encode()).hexdigest()


@dataclass
class ResultadoEnvio:
    estado: Literal["enviado", "sin_telefono", "sin_plantilla", "muy_pronto", "error_envio"]


def enviar_codigo(
    db: Session, tenant: Tenant, contacto: Contacto, v: Verificacion, erp: ClienteErp, whatsapp: ClienteWhatsApp, *,
    ahora: datetime, s: Settings,
) -> ResultadoEnvio:
    """Manda el código al WhatsApp REGISTRADO del cliente en el ERP, no al número que escribe (salvo que sea el mismo).

    Dentro de la ventana de 24 h de ese número va como mensaje normal; fuera, solo se puede con una plantilla aprobada de
    Meta (`plantilla_codigo_verificacion`). Sin plantilla no se envía: el nivel fuerte no está disponible, pero un pago o un
    ticket con verificación básica siguen funcionando."""
    if v.codigo_expira is not None:
        enviado_en = v.codigo_expira - timedelta(minutes=s.verif_codigo_vigencia_min)
        if ahora - enviado_en < ESPERA_ENTRE_CODIGOS:
            return ResultadoEnvio("muy_pronto")
    telefonos = _telefonos(erp.cliente(v.cliente_id))
    if not telefonos:
        return ResultadoEnvio("sin_telefono")
    destino = contacto.telefono if contacto.telefono in telefonos else telefonos[0]

    receptor = contacto if destino == contacto.telefono else buscar_contacto(db, tenant.id, destino)
    ultimo = receptor.ultimo_mensaje_entrante if receptor else None
    dentro_de_ventana = ultimo is not None and ahora - ultimo <= VENTANA_WHATSAPP
    if not dentro_de_ventana and not tenant.plantilla_codigo_verificacion:
        return ResultadoEnvio("sin_plantilla")

    codigo = f"{secrets.randbelow(10**6):06d}"
    try:
        if dentro_de_ventana:
            whatsapp.enviar(destino, Texto(texto=(
                f"Su código de verificación de {tenant.nombre} es {codigo}. Vale {s.verif_codigo_vigencia_min} minutos. "
                "No lo comparta con nadie: nosotros nunca se lo pediremos por otro medio.")))
        else:
            whatsapp.enviar_plantilla(destino, tenant.plantilla_codigo_verificacion, tenant.plantilla_idioma, [codigo])
    except ErrorWhatsApp as e:
        log.warning("No se pudo enviar el código de verificación: %s", e)
        return ResultadoEnvio("error_envio")

    v.codigo_hash = _hash(v, codigo)
    v.codigo_expira = ahora + timedelta(minutes=s.verif_codigo_vigencia_min)
    v.codigo_intentos = 0
    db.commit()
    return ResultadoEnvio("enviado")


def confirmar_codigo(db: Session, v: Verificacion, codigo: str, *, ahora: datetime, s: Settings
                     ) -> Literal["ok", "incorrecto", "expirado", "agotado", "sin_codigo"]:
    if not v.codigo_hash or v.codigo_expira is None:
        return "sin_codigo"
    if ahora > v.codigo_expira:
        v.codigo_hash = v.codigo_expira = None
        db.commit()
        return "expirado"
    if v.codigo_intentos >= s.verif_codigo_max_intentos:
        return "agotado"
    v.codigo_intentos += 1
    if not hmac.compare_digest(_hash(v, _SOLO_DIGITOS.sub("", codigo)), v.codigo_hash):
        if v.codigo_intentos >= s.verif_codigo_max_intentos:
            v.codigo_hash = v.codigo_expira = None  # se invalida: hay que pedir otro
            db.commit()
            return "agotado"
        db.commit()
        return "incorrecto"
    v.fuerte_en = ahora
    v.actualizado = ahora
    v.codigo_hash = v.codigo_expira = None
    v.codigo_intentos = 0
    db.commit()
    return "ok"


def quien_escribe(v: Verificacion, contacto: Contacto, nivel: str) -> dict:
    """Lo que se anota junto a un pago o ticket: quién lo reportó y qué dijo ser (declarado, no verificado)."""
    return {"telefono_origen": contacto.telefono, "nombre_declarado": v.nombre_declarado, "relacion_declarada": v.relacion,
            "numero_registrado_del_cliente": v.coincide_numero, "nivel_verificacion": nivel}
