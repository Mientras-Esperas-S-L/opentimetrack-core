"""Turnos sin fichar: los casos que no salen en el día normal.

Otra zona horaria, la noche del cambio de hora, la jornada partida, el fijo
discontinuo, el alcance de un responsable, la administración única, dos personas
decidiendo a la vez, y una falta anotada sobre un día que después resulta
trabajado.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from freezegun import freeze_time
from rest_framework.test import APIClient

from apps.common.exceptions import BusinessRuleError
from apps.common.models import tenant_context
from apps.punches.missed import (
    mark_unjustified,
    pending_missed_shifts,
    undo_unjustified,
    unjustified_missed_shifts,
)
from apps.punches.models import MissedShiftDecision, Punch, PunchType
from apps.shifts.models import Shift
from apps.tenants.models import Tenant
from apps.users.models import ActivityPeriod, Department, Role, User, Workplace

PASSWORD = "a-sufficiently-long-password"
MARTES = date(2026, 12, 1)


@pytest.fixture
def company(db):
    empresa = Tenant.objects.create(name="ACME Ltd", tax_id="B11111111", time_zone="Europe/Madrid")
    empresa.missed_shifts_since = datetime(2026, 1, 1, tzinfo=UTC)
    empresa.save(update_fields=["missed_shifts_since"])
    return empresa


def persona(company, nombre, rol=Role.EMPLOYEE, **extra):
    with tenant_context(company.id):
        return User.objects.create_user(
            email=f"{nombre.lower()}@example.com",
            password=PASSWORD,
            tenant=company,
            first_name=nombre,
            role=rol,
            **extra,
        )


def turno(company, person, day=MARTES, segments=None):
    with tenant_context(company.id):
        return Shift.objects.create(
            tenant=company,
            employee=person,
            day=day,
            segments=segments or [{"start": "09:00", "end": "17:00"}],
        )


def fichaje(company, person, when, kind=PunchType.IN):
    with tenant_context(company.id):
        return Punch.objects.create(
            tenant=company, employee=person, punch_type=kind, timestamp=when
        )


def pendientes(company, **kwargs):
    with tenant_context(company.id):
        return pending_missed_shifts(company=company, **kwargs)


# ------------------------------------------------------------- otra zona


def test_en_canarias_el_turno_acaba_una_hora_despues_que_en_madrid(company):
    ana = persona(company, "Ana")
    with tenant_context(company.id):
        canarias = Workplace.objects.create(
            tenant=company, name="Las Palmas", time_zone="Atlantic/Canary"
        )
        ana.workplace = canarias
        ana.save(update_fields=["workplace"])
    turno(company, ana, segments=[{"start": "12:00", "end": "20:00"}])  # hora canaria

    # 20:30 en Madrid son las 19:30 en Canarias: el turno sigue.
    with freeze_time("2026-12-01 19:30:00"):
        assert pendientes(company) == []
    with freeze_time("2026-12-01 20:30:00"):
        filas = pendientes(company)
    assert len(filas) == 1
    assert filas[0]["time_zone"] == "Atlantic/Canary"
    assert filas[0]["ends_at"].startswith("2026-12-01T20:00:00")


def test_en_canarias_el_fichaje_de_la_manana_cuenta_en_su_dia(company):
    ana = persona(company, "Ana")
    with tenant_context(company.id):
        canarias = Workplace.objects.create(
            tenant=company, name="Las Palmas", time_zone="Atlantic/Canary"
        )
        ana.workplace = canarias
        ana.save(update_fields=["workplace"])
    # Turno de 00:30 a 08:30 canario: entra a las 00:30 de Canarias, que en UTC
    # sigue siendo el mismo día y en Madrid ya es la 01:30.
    turno(company, ana, segments=[{"start": "00:30", "end": "08:30"}])
    fichaje(company, ana, datetime(2026, 12, 1, 0, 30, tzinfo=UTC))
    with freeze_time("2026-12-02 12:00:00"):
        assert pendientes(company) == []


# ------------------------------------------------- la noche del cambio de hora


def test_el_turno_de_noche_del_cambio_de_hora(company):
    """25/10/2026: a las 03:00 vuelven a ser las 02:00. La noche dura nueve horas."""
    ana = persona(company, "Ana")
    domingo = date(2026, 10, 24)
    turno(company, ana, day=domingo, segments=[{"start": "22:00", "end": "06:00"}])
    # Las 06:00 del 25 en Madrid, ya en invierno, son las 05:00 UTC.
    with freeze_time("2026-10-25 04:59:00"):
        assert pendientes(company) == []
    with freeze_time("2026-10-25 05:01:00"):
        assert [f["day"] for f in pendientes(company)] == ["2026-10-24"]

    fichaje(company, ana, datetime(2026, 10, 24, 20, 0, tzinfo=UTC))  # 22:00 de verano
    with freeze_time("2026-10-25 12:00:00"):
        assert pendientes(company) == []


# ------------------------------------------------------- la jornada partida


@freeze_time("2026-12-02 12:00:00")
def test_la_jornada_partida_con_fichaje_solo_por_la_tarde_no_sale(company):
    ana = persona(company, "Ana")
    turno(
        company,
        ana,
        segments=[{"start": "09:00", "end": "13:00"}, {"start": "16:00", "end": "20:00"}],
    )
    fichaje(company, ana, datetime(2026, 12, 1, 15, 0, tzinfo=UTC))
    assert pendientes(company) == []


def test_la_jornada_partida_no_sale_hasta_que_acaba_el_ultimo_tramo(company):
    ana = persona(company, "Ana")
    turno(
        company,
        ana,
        segments=[{"start": "09:00", "end": "13:00"}, {"start": "16:00", "end": "20:00"}],
    )
    with freeze_time("2026-12-01 14:00:00"):  # 15:00, entre los dos tramos
        assert pendientes(company) == []
    with freeze_time("2026-12-01 19:30:00"):
        filas = pendientes(company)
    assert len(filas) == 1
    # Los dos tramos viajan con la fila: la pantalla los necesita para proponer
    # el fichaje olvidado sin inventarse la pausa como tiempo trabajado.
    assert len(filas[0]["segments"]) == 2


# ---------------------------------------------------- el fijo discontinuo


@freeze_time("2026-12-02 12:00:00")
def test_el_fijo_discontinuo_fuera_de_campana_no_sale(company):
    ana = persona(company, "Ana", seasonal=True)
    with tenant_context(company.id):
        ActivityPeriod.objects.create(
            tenant=company, employee=ana, start_date=date(2026, 6, 1), end_date=date(2026, 9, 30)
        )
    turno(company, ana)
    assert pendientes(company) == []


@freeze_time("2026-12-02 12:00:00")
def test_el_fijo_discontinuo_dentro_de_campana_si_sale(company):
    ana = persona(company, "Ana", seasonal=True)
    with tenant_context(company.id):
        ActivityPeriod.objects.create(
            tenant=company, employee=ana, start_date=date(2026, 11, 1), end_date=date(2027, 2, 28)
        )
    turno(company, ana)
    assert len(pendientes(company)) == 1


# --------------------------------------------- baja y vuelta a la empresa


@freeze_time("2026-12-10 12:00:00")
def test_quien_volvio_tras_una_baja_sale_solo_en_los_dias_contratados(company):
    ana = persona(company, "Ana", contract_start=date(2026, 12, 3))
    turno(company, ana, day=MARTES)  # antes de volver
    turno(company, ana, day=date(2026, 12, 4))
    assert [f["day"] for f in pendientes(company)] == ["2026-12-04"]


# -------------------------------------------------- alcance del responsable


@freeze_time("2026-12-02 12:00:00")
def test_un_responsable_de_departamento_ve_y_decide_solo_lo_suyo(company):
    with tenant_context(company.id):
        obras = Department.objects.create(tenant=company, name="Obras")
        oficina = Department.objects.create(tenant=company, name="Oficina")
    jefa = persona(company, "Jefa", Role.MANAGER)
    with tenant_context(company.id):
        obras.managers.add(jefa)
    persona(company, "Dire", Role.ADMIN)
    pepe = persona(company, "Pepe", department=obras)
    rosa = persona(company, "Rosa", department=oficina)
    turno(company, pepe)
    turno(company, rosa)

    cliente = APIClient()
    cliente.force_authenticate(user=jefa)
    filas = cliente.get("/api/missed-shifts/").json()["pending"]
    assert [f["employee"] for f in filas] == [str(pepe.id)]

    ajena = cliente.post(
        "/api/missed-shifts/",
        {"employee": str(rosa.id), "day": "2026-12-01", "note": "No vino."},
        format="json",
    )
    assert ajena.status_code >= 400
    with tenant_context(company.id):
        assert not MissedShiftDecision.objects.filter(employee=rosa).exists()


# ----------------------------------------------- la administración única


@freeze_time("2026-12-02 12:00:00")
def test_la_unica_administradora_puede_anotarse_la_suya_y_queda_dicho(company):
    sola = persona(company, "Sola", Role.ADMIN)
    turno(company, sola)
    with tenant_context(company.id):
        decision = mark_unjustified(
            employee=sola, company=company, day=MARTES, decided_by=sola, note="Me lo anoto."
        )
        assert decision.decided_alone is True
        undo_unjustified(employee=sola, company=company, day=MARTES, undone_by=sola)


# ------------------------------------------------- dos personas a la vez


@freeze_time("2026-12-02 12:00:00")
def test_anotar_dos_veces_el_mismo_dia_no_revienta(company):
    """Dos administradoras pulsan a la vez: la segunda tiene que oír que ya está,
    no un error 500 por la restricción de unicidad."""
    persona(company, "Dire", Role.ADMIN)
    otra = persona(company, "Otra", Role.ADMIN)
    ana = persona(company, "Ana")
    turno(company, ana)
    with tenant_context(company.id):
        MissedShiftDecision.objects.create(
            tenant=company, employee=ana, day=MARTES, note="La primera.", decided_by=otra
        )

    cliente = APIClient()
    cliente.force_authenticate(user=otra)
    segunda = cliente.post(
        "/api/missed-shifts/",
        {"employee": str(ana.id), "day": "2026-12-01", "note": "La segunda."},
        format="json",
    )
    assert segunda.status_code in (400, 409), segunda.content


@freeze_time("2026-12-02 12:00:00")
def test_la_carrera_entre_la_comprobacion_y_el_alta(company, monkeypatch):
    """La comprobación pasa, y entre ella y el alta otra persona anota el mismo día."""
    from apps.punches import missed

    dire = persona(company, "Dire", Role.ADMIN)
    otra = persona(company, "Otra", Role.ADMIN)
    ana = persona(company, "Ana")
    turno(company, ana)

    original = missed.pending_missed_shifts

    def y_entretanto_otra(**kwargs):
        filas = original(**kwargs)
        MissedShiftDecision.objects.get_or_create(
            tenant=company, employee=ana, day=MARTES, defaults={"note": "Otra.", "decided_by": otra}
        )
        return filas

    monkeypatch.setattr(missed, "pending_missed_shifts", y_entretanto_otra)
    with tenant_context(company.id), pytest.raises(BusinessRuleError):
        mark_unjustified(employee=ana, company=company, day=MARTES, decided_by=dire, note="Yo.")


# --------------------------- una falta que después resulta día trabajado


@freeze_time("2026-12-02 12:00:00")
def test_una_falta_anotada_sobre_un_dia_que_luego_tiene_fichajes_se_senala(company):
    dire = persona(company, "Dire", Role.ADMIN)
    ana = persona(company, "Ana")
    turno(company, ana)
    with tenant_context(company.id):
        mark_unjustified(
            employee=ana, company=company, day=MARTES, decided_by=dire, note="No vino."
        )
    # Después se aprueba su corrección: sí trabajó.
    fichaje(company, ana, datetime(2026, 12, 1, 8, 0, tzinfo=UTC))
    fichaje(company, ana, datetime(2026, 12, 1, 16, 0, tzinfo=UTC), PunchType.OUT)

    with tenant_context(company.id):
        anotadas = unjustified_missed_shifts(company=company)
    assert len(anotadas) == 1
    # La falta sigue escrita, pero ya no cuadra con el registro, y quien mira la
    # lista tiene que poder verlo para deshacerla.
    assert anotadas[0]["still_missed"] is False


# ------------------------------------------------------------ rendimiento


def test_cuantas_consultas_cuesta_una_plantilla_grande(company):
    """Cien personas, un mes de turnos sin fichar: el número de consultas no puede
    crecer con la plantilla. El resumen lo pide cada minuto."""
    with tenant_context(company.id):
        gente = [
            User.objects.create_user(
                email=f"p{i}@example.com", password=PASSWORD, tenant=company, first_name=f"P{i}"
            )
            for i in range(100)
        ]
        Shift.objects.bulk_create(
            [
                Shift(
                    tenant=company,
                    employee=p,
                    day=date(2026, 11, d),
                    segments=[{"start": "09:00", "end": "17:00"}],
                )
                for p in gente
                for d in range(1, 31)
            ]
        )
    with freeze_time("2026-12-01 12:00:00"), CaptureQueriesContext(connection) as consultas:
        filas = pendientes(company)
    assert len(filas) == 3000
    assert len(consultas) < 40, f"{len(consultas)} consultas"


# ================================================================ vuelta 2


# ---------------------------------------------------- ausencias por horas


@freeze_time("2026-12-02 12:00:00")
def test_un_permiso_por_horas_que_cubre_todo_el_turno_lo_justifica(company):
    """Turno corto de mañana y un permiso aprobado justo de esas horas: no faltó."""
    from datetime import time

    from apps.absences.models import Absence, AbsenceStatus, AbsenceType

    ana = persona(company, "Ana")
    turno(company, ana, segments=[{"start": "09:00", "end": "13:00"}])
    with tenant_context(company.id):
        Absence.objects.create(
            tenant=company,
            employee=ana,
            absence_type=AbsenceType.OTHER,
            status=AbsenceStatus.APPROVED,
            start_date=MARTES,
            end_date=MARTES,
            start_time=time(9, 0),
            end_time=time(13, 0),
        )
    assert pendientes(company) == []


@freeze_time("2026-12-02 12:00:00")
def test_un_permiso_por_horas_que_cubre_solo_parte_no_lo_justifica(company):
    from datetime import time

    from apps.absences.models import Absence, AbsenceStatus, AbsenceType

    ana = persona(company, "Ana")
    turno(company, ana)  # 09:00-17:00
    with tenant_context(company.id):
        Absence.objects.create(
            tenant=company,
            employee=ana,
            absence_type=AbsenceType.OTHER,
            status=AbsenceStatus.APPROVED,
            start_date=MARTES,
            end_date=MARTES,
            start_time=time(9, 0),
            end_time=time(11, 0),
        )
    assert len(pendientes(company)) == 1


# ---------------------------------------------------- cambio de centro


@freeze_time("2026-12-10 12:00:00")
def test_el_festivo_es_el_del_centro_en_el_que_estaba_ese_dia(company):
    """Ana estaba en Sevilla el 1 (festivo allí) y pasó a Madrid el 3."""
    from apps.tenants.holidays import PublicHoliday
    from apps.users.workplace_history import remember_workplace

    ana = persona(company, "Ana")
    with tenant_context(company.id):
        sevilla = Workplace.objects.create(tenant=company, name="Sevilla")
        madrid = Workplace.objects.create(tenant=company, name="Madrid")
        ana.workplace = sevilla
        ana.save(update_fields=["workplace"])
        # El traslado con su fecha, como lo empujaría una aplicación de gestión:
        # guardar la ficha lo anotaría con la de hoy.
        User.objects.filter(pk=ana.pk).update(workplace=madrid)
        ana.refresh_from_db()
        remember_workplace(ana, on=date(2026, 12, 3))
        PublicHoliday.objects.create(tenant=company, day=MARTES, name="Local", workplace=sevilla)
        PublicHoliday.objects.create(
            tenant=company, day=date(2026, 12, 4), name="Local", workplace=sevilla
        )
    turno(company, ana, day=MARTES)  # festivo en su centro de entonces
    turno(company, ana, day=date(2026, 12, 4))  # festivo en Sevilla, pero ya está en Madrid
    assert [f["day"] for f in pendientes(company)] == ["2026-12-04"]


# ---------------------------- la falta anotada y luego el turno ya no existe


@freeze_time("2026-12-02 12:00:00")
def test_una_falta_anotada_cuyo_turno_se_borra_despues_se_senala(company):
    dire = persona(company, "Dire", Role.ADMIN)
    ana = persona(company, "Ana")
    shift = turno(company, ana)
    with tenant_context(company.id):
        mark_unjustified(
            employee=ana, company=company, day=MARTES, decided_by=dire, note="No vino."
        )
        shift.delete()
        assert unjustified_missed_shifts(company=company)[0]["still_missed"] is False


@freeze_time("2026-12-02 12:00:00")
def test_una_falta_anotada_en_un_dia_que_luego_es_festivo_se_senala(company):
    from apps.tenants.holidays import PublicHoliday

    dire = persona(company, "Dire", Role.ADMIN)
    ana = persona(company, "Ana")
    turno(company, ana)
    with tenant_context(company.id):
        mark_unjustified(
            employee=ana, company=company, day=MARTES, decided_by=dire, note="No vino."
        )
        PublicHoliday.objects.create(tenant=company, day=MARTES, name="Se nos olvidó")
        assert unjustified_missed_shifts(company=company)[0]["still_missed"] is False


@freeze_time("2026-12-02 12:00:00")
def test_una_falta_que_sigue_siendo_verdad_no_se_senala(company):
    dire = persona(company, "Dire", Role.ADMIN)
    ana = persona(company, "Ana")
    turno(company, ana)
    with tenant_context(company.id):
        mark_unjustified(
            employee=ana, company=company, day=MARTES, decided_by=dire, note="No vino."
        )
        assert unjustified_missed_shifts(company=company)[0]["still_missed"] is True


# ---------------------------------------------------- deshacer dos veces


@freeze_time("2026-12-02 12:00:00")
def test_deshacer_dos_veces_la_segunda_dice_que_no_hay_nada(company):
    dire = persona(company, "Dire", Role.ADMIN)
    otra = persona(company, "Otra", Role.ADMIN)
    ana = persona(company, "Ana")
    turno(company, ana)
    with tenant_context(company.id):
        mark_unjustified(
            employee=ana, company=company, day=MARTES, decided_by=dire, note="No vino."
        )
        undo_unjustified(employee=ana, company=company, day=MARTES, undone_by=dire)
        with pytest.raises(BusinessRuleError) as error:
            undo_unjustified(employee=ana, company=company, day=MARTES, undone_by=otra)
    assert error.value.code == "not_unjustified"


# ------------------------------------------------- la API con datos malos


@freeze_time("2026-12-02 12:00:00")
@pytest.mark.parametrize(
    "cuerpo",
    [
        {"day": "2026-12-01", "note": "x"},
        {"employee": "no-es-un-uuid", "day": "2026-12-01", "note": "x"},
        {"employee": "00000000-0000-0000-0000-000000000000", "day": "2026-12-01", "note": "x"},
        {"employee": None, "day": "ayer", "note": "x"},
        {"employee": None, "day": "2026-12-31", "note": "x"},
        {"employee": None, "day": "2026-12-01", "note": "   "},
        {"employee": None, "day": "2026-12-01", "note": "x" * 5000},
    ],
)
def test_la_api_no_revienta_con_datos_malos(company, cuerpo):
    dire = persona(company, "Dire", Role.ADMIN)
    ana = persona(company, "Ana")
    turno(company, ana)
    if "employee" in cuerpo and cuerpo["employee"] is None:
        cuerpo = {**cuerpo, "employee": str(ana.id)}
    cliente = APIClient()
    cliente.force_authenticate(user=dire)
    respuesta = cliente.post("/api/missed-shifts/", cuerpo, format="json")
    if cuerpo["note"].startswith("xxx"):
        # Una nota larguísima se recorta, no se rechaza ni revienta.
        assert respuesta.status_code in (201, 200, 400), respuesta.content
    else:
        assert 400 <= respuesta.status_code < 500, respuesta.content


# ================================================================ vuelta 5


def test_el_turno_de_noche_que_cruza_la_activacion_cuenta(company):
    """Activado a las 23:00 en mitad de un turno de 22:00 a 06:00: termina
    después, así que es de después de la activación y sale."""
    ana = persona(company, "Ana")
    turno(company, ana, segments=[{"start": "22:00", "end": "06:00"}])
    company.missed_shifts_since = datetime(2026, 12, 1, 22, 0, tzinfo=UTC)  # 23:00
    company.save(update_fields=["missed_shifts_since"])
    with freeze_time("2026-12-02 12:00:00"):
        assert [f["day"] for f in pendientes(company)] == ["2026-12-01"]


@freeze_time("2026-12-02 12:00:00")
def test_un_fichaje_anulado_despues_devuelve_la_falta_a_su_sitio(company):
    """La falta se señaló porque apareció un fichaje; si ese fichaje se anula,
    vuelve a cuadrar."""
    dire = persona(company, "Dire", Role.ADMIN)
    ana = persona(company, "Ana")
    turno(company, ana)
    with tenant_context(company.id):
        mark_unjustified(
            employee=ana, company=company, day=MARTES, decided_by=dire, note="No vino."
        )
    entrada = fichaje(company, ana, datetime(2026, 12, 1, 8, 0, tzinfo=UTC))
    with tenant_context(company.id):
        assert unjustified_missed_shifts(company=company)[0]["still_missed"] is False
        Punch.objects.filter(pk=entrada.pk).update(is_active=False)
        assert unjustified_missed_shifts(company=company)[0]["still_missed"] is True


@freeze_time("2026-12-02 12:00:00")
def test_el_resumen_y_la_cola_cuentan_lo_mismo(company):
    """El número del Resumen y las tarjetas de la cola salen del mismo cálculo."""
    dire = persona(company, "Dire", Role.ADMIN)
    for nombre in ("Ana", "Bea", "Carla"):
        turno(company, persona(company, nombre))
    cliente = APIClient()
    cliente.force_authenticate(user=dire)
    cola = cliente.get("/api/missed-shifts/").json()["pending"]
    resumen = cliente.get("/api/overview/").json()
    assert resumen["awaiting_decision"]["missed_shifts"] == len(cola) == 3


@freeze_time("2026-12-02 12:00:00")
def test_deshacer_y_volver_a_anotar(company):
    dire = persona(company, "Dire", Role.ADMIN)
    ana = persona(company, "Ana")
    turno(company, ana)
    with tenant_context(company.id):
        mark_unjustified(employee=ana, company=company, day=MARTES, decided_by=dire, note="Uno.")
        undo_unjustified(employee=ana, company=company, day=MARTES, undone_by=dire)
        mark_unjustified(employee=ana, company=company, day=MARTES, decided_by=dire, note="Dos.")
        assert [d.note for d in MissedShiftDecision.objects.filter(employee=ana)] == ["Dos."]
