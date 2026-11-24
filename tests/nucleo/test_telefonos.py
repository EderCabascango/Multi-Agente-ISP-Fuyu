import pytest

from fuyu.nucleo.telefonos import TelefonoInvalido, normalizar_telefono


@pytest.mark.parametrize(
    "entrada",
    [
        "0982892471",
        "098 289 2471",
        "098-289-2471",
        "982892471",
        "593982892471",
        "+593982892471",
        "+593 98 289 2471",
        "+593 (98) 289-2471",
        "00593982892471",
        "+593 098 289 2471",
        "5930982892471",
        "  0982892471 ",
    ],
)
def test_celular_ecuatoriano(entrada):
    assert normalizar_telefono(entrada) == "593982892471"


def test_fijo_ecuatoriano():
    assert normalizar_telefono("02 245 6789") == "59322456789"
    assert normalizar_telefono("+593 3 281 0000") == "59332810000"


def test_numeros_extranjeros_se_respetan():
    assert normalizar_telefono("+1 (305) 555-0123") == "13055550123"
    assert normalizar_telefono("+34 612 345 678") == "34612345678"


@pytest.mark.parametrize("entrada", ["", "abc", "12345", "09828924", "+593 98 289 24711", "0982 892 47"])
def test_invalidos(entrada):
    with pytest.raises(TelefonoInvalido):
        normalizar_telefono(entrada)


def test_api_no_duplica_leads(client):
    a = client.post("/leads", json={"telefono": "0982892471", "nombre": "Ana"}).json()
    b = client.post("/leads", json={"telefono": "+593 98 289 2471", "ciudad": "Ambato"}).json()
    assert a["id"] == b["id"]
    assert b["telefono"] == "593982892471"
    assert (b["nombre"], b["ciudad"]) == ("Ana", "Ambato")
    assert len(client.get("/leads").json()) == 1

    encontrado = client.get("/leads", params={"telefono": "098 289 2471"}).json()
    assert [l["id"] for l in encontrado] == [a["id"]]


def test_api_rechaza_telefono_invalido(client):
    assert client.post("/leads", json={"telefono": "123"}).status_code == 422
    assert client.get("/leads", params={"telefono": "123"}).status_code == 422
