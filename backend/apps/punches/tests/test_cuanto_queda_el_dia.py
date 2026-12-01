"""Quien aprueba una corrección ve cuánto marcaría el día.

La tarjeta decía «Salida 17:58 → Salida 17:20» y la cuenta quedaba de cabeza.
Lo que se firma al aprobar es el tiempo de trabajo del día, así que se enseña,
y tiene que ser el mismo que dará el informe una vez aprobada.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from freezegun import freeze_time
from rest_framework.test import APIClient

from apps.common.models import tenant_context
from apps.punches.corrections import CorrectionKind, approve_correction, request_correction
from apps.punches.models import Punch, PunchType
from apps.punches.preview import worked_time_if_applied
from apps.punches.services import register_punch
from apps.reports.services import build_report
from apps.tenants.models import Tenant
from apps.users.models import Role, User

DIA = date(2026, 11, 19)


@pytest.fixture
def company(db):
    return Tenant.objects.create(name="ACME Ltd", tax_id="B11111111", time_zone="Europe/Madrid")


@pytest.fixture
def employee(company):
    with tenant_context(company.id):
        yield User.objects.create_user(
            email="pablo@example.com",
            password="a-sufficiently-long-password",
            tenant=company,
            first_name="Pablo",
            last_name="Gómez",
        )


@pytest.fixture
def manager(company):
    with tenant_context(company.id):
        yield User.objects.create_user(
            email="jefa@example.com",
            password="a-sufficiently-long-password",
            tenant=company,
            first_name="Luisa",
            last_name="Ferrer",
            role=Role.MANAGER,
        )


def _horas_del_dia(employee, company):
    return build_report(employee=employee, company=company, date_from=DIA, date_to=DIA).rows[0]


@pytest.mark.django_db
def test_adelantar_la_salida_dice_las_horas_que_quedan(company, employee, manager):
    with freeze_time("2026-11-19 07:00:00"):
        register_punch(employee=employee, company=company)
    with freeze_time("2026-11-19 16:58:00"):
        salida = register_punch(employee=employee, company=company)

    correction = request_correction(
        employee=employee,
        company=company,
        requested_by=employee,
        kind=CorrectionKind.MODIFY,
        reason="olvide fichar",
        target=salida,
        proposed_type=PunchType.OUT,
        proposed_timestamp=salida.timestamp - timedelta(minutes=38),
    )

    [dia] = worked_time_if_applied(correction)
    assert dia["day"] == DIA.isoformat()
    assert dia["before_seconds"] == (9 * 60 + 58) * 60
    assert dia["after_seconds"] == (9 * 60 + 20) * 60

    # Prever no toca el registro.
    assert Punch.objects.filter(employee=employee, is_active=True).count() == 2

    # Y lo previsto es lo que el informe dice después de aprobar.
    approve_correction(correction, resolved_by=manager)
    fila = _horas_del_dia(employee, company)
    assert fila.seconds == dia["after_seconds"]
    assert fila.incidents == []


@pytest.mark.django_db
def test_cerrar_una_jornada_abierta_quita_la_incidencia(company, employee, manager):
    with freeze_time("2026-11-19 07:00:00"):
        register_punch(employee=employee, company=company)

    with freeze_time("2026-11-20 09:00:00"):
        correction = request_correction(
            employee=employee,
            company=company,
            requested_by=employee,
            kind=CorrectionKind.ADD,
            reason="olvide fichar la salida",
            proposed_type=PunchType.OUT,
            proposed_timestamp=Punch.objects.get(employee=employee).timestamp + timedelta(hours=8),
        )
        [dia] = worked_time_if_applied(correction)

    assert dia["before_seconds"] == 0
    assert dia["before_incidents"]
    assert dia["after_seconds"] == 8 * 3600
    assert dia["after_incidents"] == []


@pytest.mark.django_db
def test_la_api_lo_da_y_deja_de_darlo_al_resolverse(company, employee, manager):
    with freeze_time("2026-11-19 07:00:00"):
        register_punch(employee=employee, company=company)
    with freeze_time("2026-11-19 15:00:00"):
        salida = register_punch(employee=employee, company=company)

    correction = request_correction(
        employee=employee,
        company=company,
        requested_by=employee,
        kind=CorrectionKind.VOID,
        reason="no era mía",
        target=salida,
    )

    client = APIClient()
    client.force_authenticate(user=manager)
    url = f"/api/corrections/{correction.id}/worked-time/"

    body = client.get(url).json()
    assert body[0]["before_seconds"] == 8 * 3600
    assert body[0]["after_seconds"] == 0
    assert body[0]["after_incidents"]

    approve_correction(correction, resolved_by=manager)
    assert client.get(url).json() == []


@pytest.mark.django_db
def test_el_dia_en_curso_se_cuenta_hasta_ahora(company, employee):
    """Con la persona todavía trabajando, el día no es «00:00 → 00:00».

    Así salía: el informe cuenta como cero un día sin salida, y la tarjeta
    escondía los 43 minutos que la corrección añade.
    """
    with freeze_time("2026-12-01 08:10:00"):
        entrada = register_punch(employee=employee, company=company)

    with freeze_time("2026-12-01 13:30:00"):
        correction = request_correction(
            employee=employee,
            company=company,
            requested_by=employee,
            kind=CorrectionKind.MODIFY,
            reason="olvide fichar",
            target=entrada,
            proposed_type=PunchType.IN,
            proposed_timestamp=entrada.timestamp - timedelta(minutes=43),
        )
        [dia] = worked_time_if_applied(correction)

    assert dia["in_progress"] is True
    assert dia["before_seconds"] == (5 * 60 + 20) * 60
    assert dia["after_seconds"] == (6 * 60 + 3) * 60
    assert dia["before_incidents"] == dia["after_incidents"] == []
    # Contar hasta ahora no es fichar: el registro sigue con una sola entrada.
    assert Punch.objects.filter(employee=employee, is_active=True).count() == 1


@pytest.mark.django_db
def test_una_entrada_olvidada_hace_dias_sigue_siendo_incidencia(company, employee):
    with freeze_time("2026-11-19 07:00:00"):
        entrada = register_punch(employee=employee, company=company)

    with freeze_time("2026-11-20 09:00:00"):
        correction = request_correction(
            employee=employee,
            company=company,
            requested_by=employee,
            kind=CorrectionKind.MODIFY,
            reason="olvide fichar",
            target=entrada,
            proposed_type=PunchType.IN,
            proposed_timestamp=entrada.timestamp - timedelta(minutes=30),
        )
        [dia] = worked_time_if_applied(correction)

    assert dia["in_progress"] is False
    assert dia["after_seconds"] == 0
    assert dia["after_incidents"]
