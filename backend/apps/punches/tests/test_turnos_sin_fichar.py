"""Turnos que terminaron sin un solo fichaje, pendientes de justificar.

Lo que tiene que salir, lo que no, y las tres formas de resolverlo. La hora de
cada prueba va congelada y escrita: el caso de la noche depende de qué día es
«hoy» en Madrid, y eso no puede quedar a merced de cuándo corre la suite.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from django.core import mail
from freezegun import freeze_time
from rest_framework.test import APIClient

from apps.absences.models import Absence, AbsenceStatus
from apps.audit.models import AuditAction, AuditLog
from apps.common.exceptions import BusinessRuleError
from apps.common.models import tenant_context
from apps.punches.corrections import CorrectionKind, propose_correction, withdraw_correction
from apps.punches.missed import mark_unjustified, pending_missed_shifts, undo_unjustified
from apps.punches.models import MissedShiftDecision, Punch, PunchType
from apps.shifts.models import Shift
from apps.tenants.holidays import PublicHoliday
from apps.tenants.models import Tenant
from apps.users.models import Role, User

PASSWORD = "a-sufficiently-long-password"

# Martes 1 de diciembre de 2026. Madrid va a UTC+1 en invierno.
MARTES = date(2026, 12, 1)
# El miércoles a mediodía, hora de Madrid: el turno de mañana del martes ya acabó.
MIERCOLES_MEDIODIA = "2026-12-02 11:00:00"


@pytest.fixture
def company(db):
    empresa = Tenant.objects.create(name="ACME Ltd", tax_id="B11111111", time_zone="Europe/Madrid")
    # Activado mucho antes de las fechas de prueba, salvo donde se diga.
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
            "other": User.objects.create_user(
                email="bea@example.com", password=PASSWORD, tenant=company, first_name="Bea"
            ),
            "boss": User.objects.create_user(
                email="jefa@example.com",
                password=PASSWORD,
                tenant=company,
                first_name="Luisa",
                role=Role.MANAGER,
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


def fichaje(company, person, when, kind=PunchType.IN):
    with tenant_context(company.id):
        return Punch.objects.create(
            tenant=company, employee=person, punch_type=kind, timestamp=when
        )


def pendientes(company, **kwargs):
    with tenant_context(company.id):
        return pending_missed_shifts(company=company, **kwargs)


def client_for(user):
    c = APIClient()
    c.force_authenticate(user=user)
    return c


# --------------------------------------------------------------------- qué sale


@freeze_time(MIERCOLES_MEDIODIA)
def test_un_turno_terminado_sin_fichajes_queda_pendiente(company, people):
    turno(company, people["worker"])
    filas = pendientes(company)
    assert len(filas) == 1
    assert filas[0]["day"] == "2026-12-01"
    assert filas[0]["employee"] == str(people["worker"].id)
    assert filas[0]["expected_minutes"] == 480
    assert filas[0]["crosses_midnight"] is False


@freeze_time(MIERCOLES_MEDIODIA)
def test_con_un_fichaje_no_sale(company, people):
    turno(company, people["worker"])
    # Una entrada tarde basta: es un día con registro, no un turno sin fichar.
    fichaje(company, people["worker"], datetime(2026, 12, 1, 11, 0, tzinfo=UTC))
    assert pendientes(company) == []


@freeze_time(MIERCOLES_MEDIODIA)
def test_un_fichaje_anulado_no_cuenta(company, people):
    turno(company, people["worker"])
    punch = fichaje(company, people["worker"], datetime(2026, 12, 1, 8, 0, tzinfo=UTC))
    with tenant_context(company.id):
        Punch.objects.filter(pk=punch.pk).update(is_active=False)
    assert len(pendientes(company)) == 1


@freeze_time("2026-12-01 14:00:00")  # 15:00 en Madrid, con el turno en marcha
def test_un_turno_que_no_ha_terminado_no_sale(company, people):
    turno(company, people["worker"])
    assert pendientes(company) == []


@freeze_time("2026-12-01 16:05:00")  # 17:05 en Madrid: dentro del margen de salida
def test_dentro_del_margen_de_salida_todavia_no_sale(company, people):
    from apps.tenants.rules import WorkingTimeRules

    with tenant_context(company.id):
        reglas = WorkingTimeRules.for_company(company)
        reglas.exit_tolerance_minutes = 10
        reglas.save(update_fields=["exit_tolerance_minutes"])
    turno(company, people["worker"])
    assert pendientes(company) == []


# --------------------------------------------- desde cuándo: nunca hacia atrás


@freeze_time(MIERCOLES_MEDIODIA)
def test_lo_anterior_a_la_activacion_no_sale(company, people):
    """Activarlo no llena la cola con lo que pasó antes, cuando nadie miraba."""
    turno(company, people["worker"], day=MARTES - timedelta(days=7))
    turno(company, people["worker"], day=MARTES)
    # Se activa el lunes 30 a las 10:00 de Madrid: el martes anterior queda fuera.
    company.missed_shifts_since = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
    company.save(update_fields=["missed_shifts_since"])

    filas = pendientes(company)
    assert [f["day"] for f in filas] == ["2026-12-01"]


@freeze_time(MIERCOLES_MEDIODIA)
def test_un_turno_que_acabo_antes_de_activar_el_mismo_dia_no_sale(company, people):
    turno(company, people["worker"])  # acaba a las 17:00 de Madrid
    company.missed_shifts_since = datetime(2026, 12, 1, 17, 0, tzinfo=UTC)  # 18:00 Madrid
    company.save(update_fields=["missed_shifts_since"])
    assert pendientes(company) == []


@pytest.mark.django_db
def test_una_empresa_nueva_empieza_a_contar_desde_su_alta():
    with freeze_time("2026-12-14 08:00:00"):
        empresa = Tenant.objects.create(name="Nueva", tax_id="B22222222")
    assert empresa.missed_shifts_since == datetime(2026, 12, 14, 8, 0, tzinfo=UTC)


# ------------------------------------------------------------ lo que no salta


@freeze_time(MIERCOLES_MEDIODIA)
def test_con_ausencia_aprobada_de_dia_entero_no_sale(company, people):
    turno(company, people["worker"])
    with tenant_context(company.id):
        Absence.objects.create(
            tenant=company,
            employee=people["worker"],
            status=AbsenceStatus.APPROVED,
            start_date=MARTES,
            end_date=MARTES,
        )
    assert pendientes(company) == []


@freeze_time(MIERCOLES_MEDIODIA)
def test_con_ausencia_pendiente_no_sale_y_si_se_rechaza_vuelve(company, people):
    turno(company, people["worker"])
    with tenant_context(company.id):
        ausencia = Absence.objects.create(
            tenant=company,
            employee=people["worker"],
            status=AbsenceStatus.PENDING,
            start_date=MARTES,
            end_date=MARTES,
        )
    assert pendientes(company) == []

    with tenant_context(company.id):
        ausencia.status = AbsenceStatus.REJECTED
        ausencia.save(update_fields=["status"])
    assert len(pendientes(company)) == 1


@freeze_time(MIERCOLES_MEDIODIA)
def test_una_ausencia_que_solo_reduce_el_dia_no_lo_justifica(company, people):
    turno(company, people["worker"])
    with tenant_context(company.id):
        Absence.objects.create(
            tenant=company,
            employee=people["worker"],
            status=AbsenceStatus.APPROVED,
            start_date=MARTES,
            end_date=MARTES,
            reduction_share=40,
        )
    assert len(pendientes(company)) == 1


@freeze_time(MIERCOLES_MEDIODIA)
def test_en_festivo_no_sale(company, people):
    turno(company, people["worker"])
    with tenant_context(company.id):
        PublicHoliday.objects.create(tenant=company, day=MARTES, name="Fiesta local")
    assert pendientes(company) == []


@freeze_time(MIERCOLES_MEDIODIA)
def test_un_turno_reasignado_sale_para_quien_lo_tiene_ahora(company, people):
    shift = turno(company, people["worker"])
    with tenant_context(company.id):
        shift.employee = people["other"]
        shift.save(update_fields=["employee"])
    filas = pendientes(company)
    assert [f["employee"] for f in filas] == [str(people["other"].id)]


@freeze_time(MIERCOLES_MEDIODIA)
def test_quien_se_dio_de_baja_no_sale(company, people):
    turno(company, people["worker"])
    with tenant_context(company.id):
        worker = people["worker"]
        worker.contract_end = MARTES - timedelta(days=1)
        worker.is_active = False
        worker.save(update_fields=["contract_end", "is_active"])
    assert pendientes(company) == []


@freeze_time(MIERCOLES_MEDIODIA)
def test_con_una_propuesta_de_fichaje_en_espera_no_sale(company, people):
    turno(company, people["worker"])
    with tenant_context(company.id):
        propuesta = propose_correction(
            employee=people["worker"],
            company=company,
            proposed_by=people["admin"],
            kind=CorrectionKind.ADD,
            reason="Se olvidó de fichar la entrada.",
            proposed_type=PunchType.IN,
            proposed_timestamp=datetime(2026, 12, 1, 8, 0, tzinfo=UTC),
        )
    assert pendientes(company) == []

    with tenant_context(company.id):
        withdraw_correction(propuesta, withdrawn_by=people["admin"])
    assert len(pendientes(company)) == 1


@freeze_time(MIERCOLES_MEDIODIA)
def test_el_alcance_del_responsable_se_respeta(company, people):
    turno(company, people["worker"])
    turno(company, people["other"])
    with tenant_context(company.id):
        solo_bea = User.objects.filter(pk=people["other"].pk)
    filas = pendientes(company, scope=solo_bea)
    assert [f["employee"] for f in filas] == [str(people["other"].id)]


# ------------------------------------------------------ el turno de noche


def test_el_turno_de_noche_con_entrada_a_las_22_no_sale(company, people):
    """Entra el martes a las 22:00 y sale el miércoles a las 06:00: es del martes."""
    turno(company, people["worker"], start="22:00", end="06:00")
    fichaje(company, people["worker"], datetime(2026, 12, 1, 21, 0, tzinfo=UTC))
    fichaje(company, people["worker"], datetime(2026, 12, 2, 5, 0, tzinfo=UTC), PunchType.OUT)
    with freeze_time("2026-12-02 11:00:00"):
        assert pendientes(company) == []


def test_el_turno_de_noche_sin_fichajes_sale_una_vez_y_en_su_dia(company, people):
    turno(company, people["worker"], start="22:00", end="06:00")
    with freeze_time("2026-12-02 11:00:00"):
        filas = pendientes(company)
    assert len(filas) == 1
    assert filas[0]["day"] == "2026-12-01"
    assert filas[0]["crosses_midnight"] is True


def test_el_turno_de_noche_no_sale_hasta_que_acaba_al_dia_siguiente(company, people):
    turno(company, people["worker"], start="22:00", end="06:00")
    # Miércoles a las 05:00 de Madrid: el turno del martes sigue en marcha.
    with freeze_time("2026-12-02 04:00:00"):
        assert pendientes(company) == []


def test_un_turno_de_noche_no_toma_prestado_el_fichaje_del_dia_siguiente(company, people):
    """Ficha el miércoles por la mañana, pero el martes por la noche no vino."""
    turno(company, people["worker"], start="22:00", end="06:00")
    fichaje(company, people["worker"], datetime(2026, 12, 2, 13, 0, tzinfo=UTC))
    fichaje(company, people["worker"], datetime(2026, 12, 2, 15, 0, tzinfo=UTC), PunchType.OUT)
    with freeze_time("2026-12-02 18:00:00"):
        filas = pendientes(company)
    assert [f["day"] for f in filas] == ["2026-12-01"]


# ------------------------------------------------------ falta sin justificar


@freeze_time(MIERCOLES_MEDIODIA)
def test_anotar_la_falta_la_saca_de_la_cola_y_avisa_a_la_persona(company, people):
    turno(company, people["worker"])
    with tenant_context(company.id), django_capture_on_commit():
        decision = mark_unjustified(
            employee=people["worker"],
            company=company,
            day=MARTES,
            decided_by=people["admin"],
            note="No vino ni avisó.",
        )
    assert decision.decided_alone is False
    assert pendientes(company) == []
    # El registro no se toca.
    assert Punch.objects.filter(employee=people["worker"]).count() == 0
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == ["ana@example.com"]
    assert "01/12/2026" in mail.outbox[0].body
    assert "No vino ni avisó." in mail.outbox[0].body
    # En su idioma, no en el del código: la empresa es castellana.
    assert mail.outbox[0].subject == "Un turno tuyo consta como falta sin justificar"
    assert "Tenías turno el 01/12/2026" in mail.outbox[0].body


@freeze_time(MIERCOLES_MEDIODIA)
def test_sin_nota_no_se_anota(company, people):
    turno(company, people["worker"])
    with tenant_context(company.id), pytest.raises(BusinessRuleError) as exc:
        mark_unjustified(
            employee=people["worker"],
            company=company,
            day=MARTES,
            decided_by=people["admin"],
            note="  ",
        )
    assert exc.value.code == "note_required"


@freeze_time(MIERCOLES_MEDIODIA)
def test_un_dia_que_ya_tiene_fichaje_no_se_puede_anotar(company, people):
    turno(company, people["worker"])
    fichaje(company, people["worker"], datetime(2026, 12, 1, 8, 0, tzinfo=UTC))
    with tenant_context(company.id), pytest.raises(BusinessRuleError) as exc:
        mark_unjustified(
            employee=people["worker"],
            company=company,
            day=MARTES,
            decided_by=people["admin"],
            note="No vino.",
        )
    assert exc.value.code == "not_a_missed_shift"


@freeze_time(MIERCOLES_MEDIODIA)
def test_nadie_anota_su_propia_falta_si_hay_otra_persona(company, people):
    turno(company, people["boss"])
    with tenant_context(company.id), pytest.raises(BusinessRuleError) as exc:
        mark_unjustified(
            employee=people["boss"],
            company=company,
            day=MARTES,
            decided_by=people["boss"],
            note="Me lo anoto yo.",
        )
    assert exc.value.code == "cannot_decide_your_own"


@freeze_time(MIERCOLES_MEDIODIA)
def test_deshacer_la_devuelve_a_la_cola_y_avisa(company, people):
    turno(company, people["worker"])
    with tenant_context(company.id), django_capture_on_commit():
        mark_unjustified(
            employee=people["worker"],
            company=company,
            day=MARTES,
            decided_by=people["admin"],
            note="No vino.",
        )
        undo_unjustified(
            employee=people["worker"], company=company, day=MARTES, undone_by=people["admin"]
        )
    assert MissedShiftDecision.objects.count() == 0
    assert len(pendientes(company)) == 1
    assert len(mail.outbox) == 2


# -------------------------------------------------------------------- la API


@freeze_time(MIERCOLES_MEDIODIA)
def test_una_persona_sin_mando_no_llega_a_la_cola(company, people):
    assert client_for(people["worker"]).get("/api/missed-shifts/").status_code == 403


@freeze_time(MIERCOLES_MEDIODIA)
def test_por_la_api_se_lista_se_anota_y_se_deshace_con_auditoria(
    company, people, django_capture_on_commit_callbacks
):
    turno(company, people["worker"])
    api = client_for(people["admin"])

    listado = api.get("/api/missed-shifts/").json()
    assert [f["day"] for f in listado["pending"]] == ["2026-12-01"]
    assert listado["unjustified"] == []

    with django_capture_on_commit_callbacks(execute=True):
        anotada = api.post(
            "/api/missed-shifts/",
            {"employee": str(people["worker"].id), "day": "2026-12-01", "note": "No vino."},
            format="json",
        )
    assert anotada.status_code == 200, anotada.content
    listado = api.get("/api/missed-shifts/").json()
    assert listado["pending"] == []
    assert [f["note"] for f in listado["unjustified"]] == ["No vino."]

    with django_capture_on_commit_callbacks(execute=True):
        deshecha = api.post(
            "/api/missed-shifts/undo/",
            {"employee": str(people["worker"].id), "day": "2026-12-01"},
            format="json",
        )
    assert deshecha.status_code == 200, deshecha.content
    assert len(api.get("/api/missed-shifts/").json()["pending"]) == 1

    with tenant_context(company.id):
        acciones = list(
            AuditLog.objects.filter(target_id=people["worker"].id)
            .order_by("pk")
            .values_list("action", flat=True)
        )
    assert AuditAction.MISSED_SHIFT_UNJUSTIFIED in acciones
    assert AuditAction.MISSED_SHIFT_REOPENED in acciones


@freeze_time(MIERCOLES_MEDIODIA)
def test_el_resumen_los_cuenta_en_por_decidir(company, people):
    turno(company, people["worker"])
    resumen = client_for(people["admin"]).get("/api/overview/").json()
    assert resumen["awaiting_decision"]["missed_shifts"] == 1


# ------------------------------------------------------------------ ayudas


def django_capture_on_commit():
    """Ejecuta los `on_commit` al salir, como si la transacción se confirmara."""
    from django.test import TestCase

    return TestCase.captureOnCommitCallbacks(execute=True)
