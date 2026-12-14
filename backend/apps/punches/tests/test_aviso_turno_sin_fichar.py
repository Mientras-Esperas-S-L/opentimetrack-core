"""El aviso del día siguiente: tu turno terminó sin ningún fichaje.

Se le manda a la persona una vez, la mañana siguiente, para que pida ella la
corrección o la ausencia antes de que administración tenga que decidir. Mismo
cálculo que la cola «Sin fichar»: si allí no sale, aquí no se avisa.

Las horas van congeladas y escritas en UTC; Madrid va una hora por delante en
diciembre. La ventana de descanso por defecto es de 21:00 a 07:00.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from django.core import mail
from freezegun import freeze_time

from apps.absences.models import Absence, AbsenceStatus
from apps.common.models import tenant_context
from apps.punches.corrections import CorrectionKind, request_correction
from apps.punches.missed import mark_unjustified
from apps.punches.models import Punch, PunchReminder, PunchType
from apps.punches.reminders import missed_shift_notices_due, send_reminders
from apps.shifts.models import Shift
from apps.tenants.models import Tenant
from apps.users.models import Role, User

PASSWORD = "a-sufficiently-long-password"

MARTES = date(2026, 12, 1)
#: Miércoles a las 08:00 de Madrid: pasada la ventana de descanso.
MIERCOLES_POR_LA_MANANA = "2026-12-02 07:00:00"


@pytest.fixture
def company(db):
    empresa = Tenant.objects.create(name="ACME Ltd", tax_id="B11111111", time_zone="Europe/Madrid")
    empresa.missed_shifts_since = datetime(2026, 11, 1, tzinfo=UTC)
    empresa.save(update_fields=["missed_shifts_since"])
    return empresa


@pytest.fixture
def people(company):
    with tenant_context(company.id):
        yield {
            "worker": User.objects.create_user(
                email="ana@example.com", password=PASSWORD, tenant=company, first_name="Ana"
            ),
            "admin": User.objects.create_user(
                email="dire@example.com",
                password=PASSWORD,
                tenant=company,
                first_name="Dora",
                role=Role.ADMIN,
            ),
        }


def turno(company, person, day=MARTES, start="09:00", end="17:00"):
    with tenant_context(company.id):
        return Shift.objects.create(
            tenant=company, employee=person, day=day, segments=[{"start": start, "end": end}]
        )


def avisos(company):
    with tenant_context(company.id):
        return missed_shift_notices_due(company)


def mandar(company):
    with tenant_context(company.id):
        return send_reminders(company)


# ---------------------------------------------------------------- cuándo sale


@freeze_time(MIERCOLES_POR_LA_MANANA)
def test_a_la_manana_siguiente_se_avisa_una_vez_por_correo(company, people):
    turno(company, people["worker"])

    assert mandar(company) == 1
    assert len(mail.outbox) == 1
    correo = mail.outbox[0]
    assert correo.to == ["ana@example.com"]
    # En castellano, que es el idioma de la empresa, con el día y las horas.
    assert correo.subject == "Tu turno del 01/12/2026 no tiene fichajes"
    assert "09:00-17:00" in correo.body
    with tenant_context(company.id):
        assert PunchReminder.objects.filter(
            employee=people["worker"], day=MARTES, kind=PunchReminder.Kind.MISSED
        ).exists()


def test_no_se_repite_ni_en_la_siguiente_vuelta_ni_al_dia_siguiente(company, people):
    turno(company, people["worker"])
    with freeze_time(MIERCOLES_POR_LA_MANANA):
        assert mandar(company) == 1
    with freeze_time("2026-12-02 07:05:00"):
        assert mandar(company) == 0
    with freeze_time("2026-12-03 08:00:00"):
        assert mandar(company) == 0
    assert len(mail.outbox) == 1


@freeze_time("2026-12-01 18:00:00")  # martes 19:00 en Madrid: el turno acabó, pero es hoy
def test_el_mismo_dia_del_turno_no_se_avisa(company, people):
    turno(company, people["worker"])
    assert avisos(company) == []


@freeze_time("2026-12-02 05:00:00")  # miércoles 06:00 en Madrid: ventana de descanso
def test_en_la_ventana_de_descanso_no_se_avisa(company, people):
    turno(company, people["worker"])
    assert avisos(company) == []


@freeze_time(MIERCOLES_POR_LA_MANANA)
def test_quien_apago_los_recordatorios_no_lo_recibe(company, people):
    turno(company, people["worker"])
    with tenant_context(company.id):
        worker = people["worker"]
        worker.wants_punch_reminders = False
        worker.save(update_fields=["wants_punch_reminders"])
    assert avisos(company) == []


@freeze_time(MIERCOLES_POR_LA_MANANA)
def test_lo_anterior_a_la_activacion_no_se_avisa(company, people):
    turno(company, people["worker"])
    company.missed_shifts_since = datetime(2026, 12, 1, 17, 0, tzinfo=UTC)
    company.save(update_fields=["missed_shifts_since"])
    assert avisos(company) == []


@freeze_time("2026-12-08 08:00:00")
def test_un_turno_de_hace_una_semana_no_se_avisa_de_golpe(company, people):
    turno(company, people["worker"])
    assert avisos(company) == []


# ------------------------------------------------------- resuelto o en trámite


@freeze_time(MIERCOLES_POR_LA_MANANA)
def test_con_un_fichaje_no_se_avisa(company, people):
    turno(company, people["worker"])
    with tenant_context(company.id):
        Punch.objects.create(
            tenant=company,
            employee=people["worker"],
            punch_type=PunchType.IN,
            timestamp=datetime(2026, 12, 1, 8, 0, tzinfo=UTC),
        )
    assert avisos(company) == []


@freeze_time(MIERCOLES_POR_LA_MANANA)
def test_con_ausencia_aprobada_no_se_avisa(company, people):
    turno(company, people["worker"])
    with tenant_context(company.id):
        Absence.objects.create(
            tenant=company,
            employee=people["worker"],
            status=AbsenceStatus.APPROVED,
            start_date=MARTES,
            end_date=MARTES,
        )
    assert avisos(company) == []


@freeze_time(MIERCOLES_POR_LA_MANANA)
def test_si_ya_pidio_la_correccion_no_se_le_avisa(company, people):
    turno(company, people["worker"])
    with tenant_context(company.id):
        request_correction(
            employee=people["worker"],
            company=company,
            requested_by=people["worker"],
            kind=CorrectionKind.ADD,
            reason="Se me olvidó fichar la entrada.",
            proposed_type=PunchType.IN,
            proposed_timestamp=datetime(2026, 12, 1, 8, 0, tzinfo=UTC),
        )
    assert avisos(company) == []


@freeze_time(MIERCOLES_POR_LA_MANANA)
def test_si_ya_esta_anotada_como_falta_no_se_avisa(company, people):
    turno(company, people["worker"])
    with tenant_context(company.id):
        mark_unjustified(
            employee=people["worker"],
            company=company,
            day=MARTES,
            decided_by=people["admin"],
            note="No vino.",
        )
    assert [a for a in avisos(company) if a.employee == people["worker"]] == []


# ------------------------------------------------------------ turno de noche


def test_el_turno_de_noche_se_avisa_al_acabar_y_con_su_dia(company, people):
    turno(company, people["worker"], start="22:00", end="06:00")
    # Miércoles 06:30 en Madrid: el turno ya acabó, pero sigue la ventana de descanso.
    with freeze_time("2026-12-02 05:30:00"):
        assert avisos(company) == []
    with freeze_time(MIERCOLES_POR_LA_MANANA):
        due = avisos(company)
    assert [(a.employee, a.day) for a in due] == [(people["worker"], MARTES)]


def test_el_turno_de_noche_con_su_entrada_a_las_22_no_se_avisa(company, people):
    turno(company, people["worker"], start="22:00", end="06:00")
    with tenant_context(company.id):
        Punch.objects.create(
            tenant=company,
            employee=people["worker"],
            punch_type=PunchType.IN,
            timestamp=datetime(2026, 12, 1, 21, 0, tzinfo=UTC),
        )
        Punch.objects.create(
            tenant=company,
            employee=people["worker"],
            punch_type=PunchType.OUT,
            timestamp=datetime(2026, 12, 2, 5, 0, tzinfo=UTC),
        )
    with freeze_time(MIERCOLES_POR_LA_MANANA):
        assert avisos(company) == []


# --------------------------------------------------- no toca los otros avisos


@freeze_time(MIERCOLES_POR_LA_MANANA)
def test_el_aviso_no_registra_nada(company, people):
    turno(company, people["worker"])
    mandar(company)
    with tenant_context(company.id):
        assert Punch.objects.filter(employee=people["worker"]).count() == 0
    # Y sigue en la cola de administración: avisar no es resolver.
    from apps.punches.missed import pending_missed_shifts

    with tenant_context(company.id):
        assert len(pending_missed_shifts(company=company)) == 1
