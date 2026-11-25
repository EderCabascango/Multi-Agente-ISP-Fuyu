"""Base de conocimiento: ingesta, versiones, búsqueda aislada por ISP y uso desde los agentes."""

import io

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from sqlalchemy import select

from fuyu.conocimiento import ingesta
from fuyu.conocimiento.busqueda import buscar
from fuyu.conocimiento.modelos import Documento, Fragmento
from fuyu.conocimiento.rutas import get_embeber
from fuyu.main import app
from fuyu.nucleo.modelos import Tenant
from tests.conftest import tenant_id
from tests.orquestador.conftest import erp_mock, isp_completo  # noqa: F401  (fixtures)
from tests.orquestador.fake import ModeloFalso, clasif, dice, embedding_falso, llama

POLITICA = """Política de cortes del servicio.

El corte por mora se aplica a partir de los cinco días posteriores al vencimiento de la factura.
Para evitar el corte, el cliente puede reportar su pago por WhatsApp con el comprobante.

La reconexión se realiza en las dos horas siguientes a la validación del pago por parte de cobranza."""

PLANES = """Planes vigentes noviembre.

El plan Hogar 100 cuesta veinticinco dólares mensuales e incluye instalación gratuita durante la promoción de lanzamiento."""


def embeber(textos):
    return [embedding_falso(t) for t in textos]


@pytest.fixture
def api(client):
    app.dependency_overrides[get_embeber] = lambda: embeber
    yield client
    app.dependency_overrides.pop(get_embeber, None)


def subir(c, nombre: str, contenido: str | bytes, **kw):
    datos = contenido.encode() if isinstance(contenido, str) else contenido
    return c.post("/documentos", files={"archivo": (nombre, datos)}, **kw)


def pdf_con(*paginas: str) -> bytes:
    """Un PDF real con texto, hecho con pypdf (sin dependencias extra)."""
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    w = PdfWriter()
    for texto in paginas:
        p = w.add_blank_page(300, 300)
        flujo = DecodedStreamObject()
        flujo.set_data(f"BT /F1 12 Tf 20 150 Td ({texto}) Tj ET".encode())
        p[NameObject("/Contents")] = w._add_object(flujo)
        fuente = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                                   NameObject("/BaseFont"): NameObject("/Helvetica")})
        p[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): fuente})})
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


# ---------- Troceado ----------

def test_trocear_respeta_parrafos_y_tamano():
    texto = "\n\n".join(f"Párrafo {i}. " + "palabra " * 60 for i in range(8))
    frag = ingesta.trocear([(1, texto)])
    assert len(frag) > 1 and all(len(t) <= ingesta.TAM_FRAGMENTO + ingesta.SOLAPE + 20 for _, t in frag)
    assert all(p == 1 for p, _ in frag)


def test_un_parrafo_gigante_se_corta_sin_perder_texto():
    texto = "Una oración corta. " * 200
    frag = ingesta.trocear([(None, texto)])
    assert len(frag) > 3 and all(len(t) <= ingesta.TAM_FRAGMENTO for _, t in frag)
    assert "Una oración corta." in frag[0][1]


def test_extraer_rechaza_lo_que_no_tiene_texto_o_no_es_pdf():
    with pytest.raises(ingesta.DocumentoInvalido, match="no tiene texto"):
        ingesta.extraer("txt", b"   \n  ")
    with pytest.raises(ingesta.DocumentoInvalido, match="No se pudo leer"):
        ingesta.extraer("pdf", b"no soy un pdf")
    with pytest.raises(ingesta.DocumentoInvalido, match="Solo se admiten"):
        ingesta.tipo_de("planes.docx")


# ---------- API ----------

def test_subir_un_pdf_con_paginas(api, db):
    r = subir(api, "manual.pdf", pdf_con("Reiniciar el router treinta segundos", "Revisar la luz roja LOS en la ONU"))
    assert r.status_code == 201
    d = r.json()["documento"]
    assert (d["nombre"], d["version"], d["tipo"], d["paginas"], d["activo"]) == ("manual.pdf", 1, "pdf", 2, True)
    paginas = {f.pagina for f in db.scalars(select(Fragmento))}
    assert paginas == {1, 2}


def test_misma_subida_no_hace_nada_y_una_nueva_version_desactiva_la_anterior(api, db):
    assert subir(api, "politica.md", POLITICA).status_code == 201
    repetida = subir(api, "politica.md", POLITICA)
    assert repetida.status_code == 200 and repetida.json()["sin_cambios"] is True

    nueva = subir(api, "politica.md", POLITICA.replace("cinco días", "diez días"))
    assert nueva.status_code == 201 and nueva.json()["reemplazo"] is True and nueva.json()["documento"]["version"] == 2
    vigentes = api.get("/documentos").json()
    assert [(d["nombre"], d["version"]) for d in vigentes] == [("politica.md", 2)]
    assert len(api.get("/documentos", params={"solo_activos": False}).json()) == 2


def test_la_busqueda_solo_ve_la_version_vigente(api, db):
    subir(api, "politica.md", POLITICA)
    subir(api, "politica.md", POLITICA.replace("cinco días", "diez días"))
    pasajes = buscar(db, tenant_id(), "cuándo se aplica el corte por mora", embeber)
    assert pasajes and all(p.version == 2 for p in pasajes) and "diez días" in pasajes[0].texto


def test_busqueda_devuelve_lo_relevante_con_su_cita(api, db):
    subir(api, "politica.md", POLITICA)
    subir(api, "planes.md", PLANES)
    [primero, *_] = buscar(db, tenant_id(), "cuánto cuesta el plan Hogar 100", embeber)
    assert primero.documento == "planes.md" and "veinticinco dólares" in primero.texto and primero.cita() == "planes.md v1"
    assert buscar(db, tenant_id(), "receta de ceviche de camarón", embeber) == []  # sin relación: no se inventa


def test_buscar_por_la_api(api):
    subir(api, "politica.md", POLITICA)
    r = api.get("/documentos/buscar", params={"q": "reconexión después del pago"})
    assert r.status_code == 200 and "reconexión" in r.json()[0]["texto"].lower()


def test_desactivar_un_documento_lo_saca_de_las_respuestas(api, db):
    d = subir(api, "planes.md", PLANES).json()["documento"]
    assert api.delete(f"/documentos/{d['id']}").status_code == 204
    assert buscar(db, tenant_id(), "plan Hogar 100", embeber) == []
    assert api.delete("/documentos/9999").status_code == 404


def test_archivos_invalidos(api):
    assert subir(api, "planes.docx", "x").status_code == 422
    assert subir(api, "vacio.txt", "   ").status_code == 422
    assert subir(api, "roto.pdf", b"%PDF-basura").status_code == 422


def test_si_el_proveedor_de_embeddings_falla_no_se_guarda_nada(client, db):
    def roto(textos):
        raise RuntimeError("OpenAI caído")

    app.dependency_overrides[get_embeber] = lambda: roto
    try:
        assert subir(client, "politica.md", POLITICA).status_code == 502
    finally:
        app.dependency_overrides.pop(get_embeber, None)
    assert db.scalars(select(Documento)).all() == []


def test_sin_llm_configurado_responde_503(client):
    assert subir(client, "politica.md", POLITICA).status_code == 503


def test_exige_clave_de_isp(api):
    assert api.get("/documentos", headers={"X-API-Key": "mala"}).status_code == 401


# ---------- Aislamiento entre ISPs ----------

def test_un_isp_nunca_ve_los_documentos_de_otro(api, db, client_superadmin):
    subir(api, "politica.md", POLITICA)
    b = client_superadmin.post("/admin/tenants", json={"slug": "isp-b", "nombre": "ISP B", "agentes": ["ventas"]}).json()
    clave = client_superadmin.post(f"/admin/tenants/{b['id']}/claves", json={"nombre": "ERP"}).json()["clave"]
    ajeno = {"X-API-Key": clave}
    assert api.get("/documentos", headers=ajeno).json() == []
    assert api.get("/documentos/buscar", params={"q": "corte por mora"}, headers=ajeno).json() == []
    d = api.get("/documentos").json()[0]
    assert api.delete(f"/documentos/{d['id']}", headers=ajeno).status_code == 404
    assert buscar(db, b["id"], "corte por mora", embeber) == []
    subir(api, "politica.md", "Política propia del ISP B sobre cortes.", headers=ajeno)
    assert [x["version"] for x in api.get("/documentos", headers=ajeno).json()] == [1]  # su versión 1, no la 2 de Fuyu


# ---------- Desde un agente ----------

def test_el_agente_cita_el_documento_con_la_herramienta(api, db, isp_completo, erp_mock):
    from fuyu.nucleo.config import get_settings
    from fuyu.orquestador import Orquestador
    from tests.agentes.pagos.conftest import MARIA, texto_msg
    from fuyu.nucleo.modelos import Contacto

    subir(api, "politica.md", POLITICA)
    llm = ModeloFalso(pequeno=[clasif("deuda")],
                      grande=[llama("buscar_conocimiento", {"consulta": "cuándo cortan el servicio por mora"}),
                              dice("El corte se aplica a los cinco días del vencimiento (politica.md v1).")])
    orq = Orquestador(llm, fabrica_erp=lambda _t: erp_mock, settings=get_settings())
    c = Contacto(tenant_id=tenant_id(), telefono=MARIA)
    db.add(c)
    db.commit()
    [r] = orq.responder(db, db.get(Tenant, tenant_id()), c, texto_msg("cuándo me cortan por no pagar?"))
    assert "cinco días" in r.texto
    resultado = llm.de("grande")[1]["mensajes"][-1]["content"]
    assert '"encontrado": true' in resultado and "politica.md v1" in resultado and "cinco días" in resultado


def test_herramienta_sin_resultados_le_dice_al_modelo_que_no_invente(db, isp_completo):
    from fuyu.gateway import Contexto, ToolGateway

    gw = ToolGateway(db, Contexto(tenant=isp_completo, agente="soporte", conversacion="c", embeber=embeber))
    r = gw.ejecutar("buscar_conocimiento", {"consulta": "política de reembolsos"})
    assert r.ok and r.datos["encontrado"] is False and "No lo inventes" in r.datos["nota"]
    sin_llm = ToolGateway(db, Contexto(tenant=isp_completo, agente="soporte", conversacion="c"))
    assert sin_llm.ejecutar("buscar_conocimiento", {"consulta": "política"}).codigo == "conocimiento_no_disponible"
