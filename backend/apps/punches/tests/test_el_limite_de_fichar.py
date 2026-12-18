"""El límite de fichajes por minuto, y que algo lo aplique.

`"punch": "10/min"` estaba en `DEFAULT_THROTTLE_RATES` y ninguna vista lo
usaba: DRF solo lee una cubeta con nombre cuando la vista la pide. Una persona,
o un guion con su sesión, podía mandar fichajes sin parar, y cada uno escribe en
el registro encadenado, que no se borra.

Lo que se prueba es que el límite está conectado, que corta cerca de donde dice
y que no toca nada más: ni la lista ni el estado del día, ni a la persona de al
lado.
"""

from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.common.models import tenant_context
from apps.tenants.models import Tenant
from apps.users.models import Role, User


@pytest.fixture
def company(db):
    return Tenant.objects.create(name="ACME Ltd", tax_id="B11111111")


def persona(company, email):
    with tenant_context(company.id):
        return User.objects.create_user(
            email=email,
            password="a-sufficiently-long-password",
            tenant=company,
            first_name=email.split("@")[0],
            role=Role.EMPLOYEE,
        )


def cliente(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def fichar(client, veces):
    return [client.post("/api/punches/", {}, format="json").status_code for _ in range(veces)]


@pytest.mark.django_db
def test_fichar_sin_parar_acaba_en_429(company):
    codes = fichar(cliente(persona(company, "ana@acme.test")), 12)

    assert 429 in codes, f"doce fichajes seguidos y ninguno rechazado: {codes}"
    # Corta en el undécimo, no en un número cualquiera.
    assert codes.index(429) == 10


@pytest.mark.django_db
def test_el_429_dice_cuando_volver(company):
    client = cliente(persona(company, "ana@acme.test"))
    fichar(client, 10)

    response = client.post("/api/punches/", {}, format="json")

    assert response.status_code == 429
    assert int(response["Retry-After"]) > 0


@pytest.mark.django_db
def test_la_cubeta_es_de_cada_persona(company):
    fichar(cliente(persona(company, "ana@acme.test")), 12)

    codes = fichar(cliente(persona(company, "bea@acme.test")), 3)

    assert 429 not in codes


@pytest.mark.django_db
def test_leer_no_gasta_la_cubeta_de_fichar(company):
    """El panel pide la lista y el estado del día varias veces por pantalla."""
    client = cliente(persona(company, "ana@acme.test"))

    lecturas = [client.get("/api/punches/").status_code for _ in range(15)]
    lecturas += [client.get("/api/punches/today/").status_code for _ in range(15)]
    codes = fichar(client, 3)

    assert set(lecturas) == {200}
    assert 429 not in codes
