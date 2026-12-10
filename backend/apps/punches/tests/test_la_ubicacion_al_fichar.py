"""Dónde se ficha, para quien empieza la jornada en la calle.

Lo que se fija: la ubicación solo se guarda si la empresa lo tiene encendido; apagado,
lo que mande el dispositivo se tira. Nunca se rechaza un fichaje por no traerla, y
se borra con la purga de los metadatos de seguridad, sin romper el sello del registro.
"""

from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.common.models import tenant_context
from apps.punches.models import Punch
from apps.tenants.models import Tenant
from apps.users.models import User

URL = "/api/punches/"
AQUI = {"lat": 40.4086123456, "lon": -3.7004, "accuracy": 12.4}


@pytest.fixture
def company(db):
    return Tenant.objects.create(name="ACME Ltd", tax_id="B11111111", time_zone="Europe/Madrid")


@pytest.fixture
def rosa(company):
    with tenant_context(company.id):
        return User.objects.create_user(
            email="rosa@acme.example",
            password="a-sufficiently-long-password",
            tenant=company,
            employee_id="EMP-1",
        )


def _como(person):
    client = APIClient()
    client.force_authenticate(user=person)
    return client


def _encender(company):
    company.punch_location = True
    company.save(update_fields=["punch_location"])


def _el_fichaje(company):
    with tenant_context(company.id):
        return Punch.objects.get()


@pytest.mark.django_db
def test_apagado_por_defecto_y_lo_que_manda_el_movil_se_tira(company, rosa):
    assert company.punch_location is False
    answer = _como(rosa).post(
        URL, {"location": AQUI, "evidence": {"location": AQUI}}, format="json"
    )

    assert answer.status_code == 201
    assert answer.json()["location"] is None
    assert "location" not in _el_fichaje(company).evidence


@pytest.mark.django_db
def test_encendido_se_guarda_redondeada_y_se_devuelve(company, rosa):
    _encender(company)
    answer = _como(rosa).post(URL, {"location": AQUI}, format="json")

    assert answer.status_code == 201
    assert answer.json()["location"] == {"lat": 40.408612, "lon": -3.7004, "accuracy": 12}
    assert _el_fichaje(company).evidence["location"]["lat"] == 40.408612


@pytest.mark.django_db
def test_sin_ubicacion_se_ficha_igual(company, rosa):
    _encender(company)
    answer = _como(rosa).post(URL, {}, format="json")
    assert answer.status_code == 201
    assert answer.json()["location"] is None


@pytest.mark.django_db
def test_una_ubicacion_imposible_se_rechaza(company, rosa):
    _encender(company)
    answer = _como(rosa).post(URL, {"location": {"lat": 91, "lon": 0}}, format="json")
    assert answer.status_code == 400


@pytest.mark.django_db
def test_hoy_dice_si_la_empresa_la_guarda(company, rosa):
    assert _como(rosa).get("/api/punches/today/").json()["punch_location"] is False
    _encender(company)
    assert _como(rosa).get("/api/punches/today/").json()["punch_location"] is True


@pytest.mark.django_db
def test_la_ubicacion_no_entra_en_el_sello(company, rosa):
    _encender(company)
    _como(rosa).post(URL, {"location": AQUI}, format="json")
    punch = _el_fichaje(company)
    with tenant_context(company.id):
        sello = punch.hash_integrity
        Punch.objects.filter(pk=punch.pk).update(evidence={})
        punch.refresh_from_db()
        # Purgada la ubicación, el fichaje sigue verificando con el sello de siempre.
        assert punch.hash_integrity == sello
        assert punch.verify_hash()
