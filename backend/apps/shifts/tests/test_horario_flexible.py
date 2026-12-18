"""Horario flexible: la hora del turno es una referencia, no una cita.

Una plantilla marcada como flexible cambia tres cosas y nada más:

- el aviso de entrada sale a la hora del turno, sin el margen de la empresa;
- nadie llega tarde, y lo que falte se mide en horas, no en la hora de salida;
- el aviso de salida sale al cumplir las horas, contadas desde que entró.

Las horas debidas, las extra y lo que se ficha no cambian. Las horas van
congeladas y escritas en UTC; Madrid va una hora por delante en diciembre.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from freezegun import freeze_time
from rest_framework.test import APIClient

from apps.common.models import tenant_context
from apps.punches.models import Punch, PunchInterval, PunchReminder, PunchType
from apps.punches.reminders import reminders_due
from apps.shifts.models import Shift, ShiftPattern
from apps.shifts.services import day_reconciliation
from apps.tenants.models import Tenant
from apps.tenants.rules import WorkingTimeRules
from apps.users.models import Role, User

PASSWORD = "a-sufficiently-long-password"
MARTES = date(2026, 12, 1)


@pytest.fixture
def company(db):
    return Tenant.objects.create(name="ACME Ltd", tax_id="B11111111", time_zone="Europe/Madrid")


@pytest.fixture
def worker(company):
    with tenant_context(company.id):
        return User.objects.create_user(
            email="ana@example.com", password=PASSWORD, tenant=company, first_name="Ana"
        )


@pytest.fixture
def admin(company):
    with tenant_context(company.id):
        return User.objects.create_user(
            email="dire@example.com",
            password=PASSWORD,
            tenant=company,
            first_name="Dora",
            role=Role.ADMIN,
        )


def plantilla(company, *, flexible, name=None):
    with tenant_context(company.id):
        return ShiftPattern.objects.create(
            tenant=company,
            name=name or ("Flexible" if flexible else "Fijo"),
            segments=[{"start": "08:00", "end": "16:00"}],
            flexible=flexible,
        )


def turno(company, person, pattern, day=MARTES):
    with tenant_context(company.id):
        return Shift.objects.create(
            tenant=company,
            employee=person,
            day=day,
            pattern=pattern,
            segments=list(pattern.segments) if pattern else [{"start": "08:00", "end": "16:00"}],
        )


def fichar(company, person, tipo, hora_utc, interval=PunchInterval.WORK, day=MARTES):
    with tenant_context(company.id):
        Punch.objects.create(
            tenant=company,
            employee=person,
            punch_type=tipo,
            interval=interval,
            timestamp=datetime(day.year, day.month, day.day, *hora_utc, tzinfo=UTC),
        )


def margenes(company, entrada, salida=0):
    with tenant_context(company.id):
        reglas = WorkingTimeRules.for_company(company)
        reglas.entry_tolerance_minutes = entrada
        reglas.exit_tolerance_minutes = salida
        reglas.save()


def avisos(company, kind):
    with tenant_context(company.id):
        return [r.employee for r in reminders_due(company) if r.kind == kind]


def conciliacion(company, person, day=MARTES):
    with tenant_context(company.id):
        return day_reconciliation(employee=person, company=company, day=day)


# ------------------------------------------------------------ aviso de entrada


def test_con_horario_flexible_la_entrada_se_recuerda_a_su_hora_aunque_haya_margen(company, worker):
    """La empresa tiene dos horas de margen para no marcar tarde a nadie. Con
    horario flexible el margen no pinta nada: se avisa a las 8:00."""
    margenes(company, entrada=120)
    turno(company, worker, plantilla(company, flexible=True))
    with freeze_time("2026-12-01 06:55:00"):  # 07:55
        assert avisos(company, PunchReminder.Kind.CLOCK_IN) == []
    with freeze_time("2026-12-01 07:00:00"):  # 08:00
        assert avisos(company, PunchReminder.Kind.CLOCK_IN) == [worker]


def test_sin_horario_flexible_el_margen_sigue_retrasando_el_aviso(company, worker):
    margenes(company, entrada=120)
    turno(company, worker, plantilla(company, flexible=False))
    with freeze_time("2026-12-01 07:00:00"):  # 08:00
        assert avisos(company, PunchReminder.Kind.CLOCK_IN) == []
    with freeze_time("2026-12-01 09:00:00"):  # 10:00
        assert avisos(company, PunchReminder.Kind.CLOCK_IN) == [worker]


@freeze_time("2026-12-01 07:30:00")  # 08:30
def test_quien_ya_ficho_antes_de_su_hora_no_recibe_el_aviso_de_entrada(company, worker):
    turno(company, worker, plantilla(company, flexible=True))
    fichar(company, worker, PunchType.IN, (5, 35))  # 06:35
    assert avisos(company, PunchReminder.Kind.CLOCK_IN) == []


@freeze_time("2026-12-01 07:00:00")
def test_un_dia_sin_plantilla_no_es_flexible(company, worker):
    """Un turno puesto a mano, sin plantilla de origen, sigue con el margen."""
    margenes(company, entrada=120)
    turno(company, worker, None)
    assert avisos(company, PunchReminder.Kind.CLOCK_IN) == []


# ------------------------------------------------------------- aviso de salida


def test_con_horario_flexible_la_salida_se_recuerda_a_las_ocho_horas_de_entrar(company, worker):
    """Entra a las 7:00 en un turno de 8:00 a 16:00: a las 15:00 ya lleva sus
    ocho horas y se le avisa, sin esperar a las 16:00."""
    turno(company, worker, plantilla(company, flexible=True))
    fichar(company, worker, PunchType.IN, (6, 0))  # 07:00
    with freeze_time("2026-12-01 13:55:00"):  # 14:55
        assert avisos(company, PunchReminder.Kind.CLOCK_OUT) == []
    with freeze_time("2026-12-01 14:00:00"):  # 15:00
        assert avisos(company, PunchReminder.Kind.CLOCK_OUT) == [worker]


def test_con_horario_flexible_quien_sale_a_su_hora_recibe_el_aviso_antes_de_irse(company, worker):
    """El caso que lo destapó. Entra a las 08:00:15; a las 16:00:00 le faltan
    quince segundos para sus ocho horas, así que esa vuelta no avisa. Con vueltas
    de cinco minutos la siguiente era a las 16:05 y a las 16:02 ya había fichado
    la salida sin aviso. Cada minuto, el aviso sale a las 16:01."""
    turno(company, worker, plantilla(company, flexible=True))
    fichar(company, worker, PunchType.IN, (7, 0, 15))  # 08:00:15
    with freeze_time("2026-12-01 15:00:00"):  # 16:00:00
        assert avisos(company, PunchReminder.Kind.CLOCK_OUT) == []
    with freeze_time("2026-12-01 15:01:00"):  # 16:01:00
        assert avisos(company, PunchReminder.Kind.CLOCK_OUT) == [worker]


def test_sin_horario_flexible_la_salida_espera_al_fin_del_turno(company, worker):
    turno(company, worker, plantilla(company, flexible=False))
    fichar(company, worker, PunchType.IN, (6, 0))  # 07:00
    with freeze_time("2026-12-01 14:00:00"):  # 15:00, ya lleva ocho
        assert avisos(company, PunchReminder.Kind.CLOCK_OUT) == []
    with freeze_time("2026-12-01 15:00:00"):  # 16:00
        assert avisos(company, PunchReminder.Kind.CLOCK_OUT) == [worker]


def test_con_horario_flexible_quien_entra_tarde_recibe_el_aviso_al_cumplir(company, worker):
    turno(company, worker, plantilla(company, flexible=True))
    fichar(company, worker, PunchType.IN, (8, 30))  # 09:30
    with freeze_time("2026-12-01 15:05:00"):  # 16:05, lleva 6 h 35
        assert avisos(company, PunchReminder.Kind.CLOCK_OUT) == []
    with freeze_time("2026-12-01 16:30:00"):  # 17:30
        assert avisos(company, PunchReminder.Kind.CLOCK_OUT) == [worker]


def test_con_horario_flexible_la_pausa_no_cuenta_para_el_aviso_de_salida(company, worker):
    """Entra a las 7:00 y para media hora: las ocho horas llegan a las 15:30."""
    turno(company, worker, plantilla(company, flexible=True))
    fichar(company, worker, PunchType.IN, (6, 0))  # 07:00
    fichar(company, worker, PunchType.IN, (10, 0), interval=PunchInterval.BREAK)  # 11:00
    fichar(company, worker, PunchType.OUT, (10, 30), interval=PunchInterval.BREAK)  # 11:30
    with freeze_time("2026-12-01 14:15:00"):  # 15:15
        assert avisos(company, PunchReminder.Kind.CLOCK_OUT) == []
    with freeze_time("2026-12-01 14:35:00"):  # 15:35
        assert avisos(company, PunchReminder.Kind.CLOCK_OUT) == [worker]


# ---------------------------------------------------------- la conciliación


def test_con_horario_flexible_nadie_llega_tarde(company, worker):
    margenes(company, entrada=0)
    turno(company, worker, plantilla(company, flexible=True))
    fichar(company, worker, PunchType.IN, (8, 30))  # 09:30
    fichar(company, worker, PunchType.OUT, (16, 30))  # 17:30, ocho horas
    dia = conciliacion(company, worker)
    assert dia.late_minutes == 0
    assert dia.early_minutes == 0
    assert dia.status == "OK"


def test_sin_horario_flexible_entrar_a_las_nueve_y_media_es_tarde(company, worker):
    margenes(company, entrada=0)
    turno(company, worker, plantilla(company, flexible=False))
    fichar(company, worker, PunchType.IN, (8, 30))
    fichar(company, worker, PunchType.OUT, (16, 30))
    dia = conciliacion(company, worker)
    assert dia.late_minutes == 90
    assert dia.status == "LATE"


def test_con_horario_flexible_salir_antes_de_las_16_tras_cumplir_no_es_salir_antes(company, worker):
    turno(company, worker, plantilla(company, flexible=True))
    fichar(company, worker, PunchType.IN, (6, 0))  # 07:00
    fichar(company, worker, PunchType.OUT, (14, 0))  # 15:00
    dia = conciliacion(company, worker)
    assert (dia.early_minutes, dia.status) == (0, "OK")


def test_con_horario_flexible_lo_que_falta_se_mide_en_horas(company, worker):
    """Entra a las 9:00 y se va a las 15:00: le faltan dos horas, aunque se
    haya ido antes de las 16:00 solo una."""
    turno(company, worker, plantilla(company, flexible=True))
    fichar(company, worker, PunchType.IN, (8, 0))  # 09:00
    fichar(company, worker, PunchType.OUT, (14, 0))  # 15:00
    dia = conciliacion(company, worker)
    assert (dia.early_minutes, dia.status) == (120, "LEFT_EARLY")


def test_con_horario_flexible_las_horas_extra_se_cuentan_igual(company, worker):
    turno(company, worker, plantilla(company, flexible=True))
    fichar(company, worker, PunchType.IN, (6, 0))  # 07:00
    fichar(company, worker, PunchType.OUT, (15, 0))  # 16:00, nueve horas
    dia = conciliacion(company, worker)
    assert (dia.expected_minutes, dia.worked_minutes, dia.overtime_minutes) == (480, 540, 60)
    assert dia.status == "OVERTIME"


def test_marcar_la_plantilla_vale_para_los_dias_ya_puestos(company, worker):
    """El flag se lee de la plantilla tal como está hoy: marcarla flexible
    cambia los avisos de los días que ya estaban en el cuadrante."""
    margenes(company, entrada=0)
    fija = plantilla(company, flexible=False)
    turno(company, worker, fija)
    fichar(company, worker, PunchType.IN, (8, 30))
    fichar(company, worker, PunchType.OUT, (16, 30))
    assert conciliacion(company, worker).status == "LATE"
    with tenant_context(company.id):
        ShiftPattern.objects.filter(pk=fija.pk).update(flexible=True)
    assert conciliacion(company, worker).status == "OK"


# --------------------------------------------------------------- la API


def cliente(quien):
    c = APIClient()
    c.force_authenticate(user=quien)
    return c


def test_la_plantilla_guarda_y_devuelve_si_es_flexible(company, admin):
    client = cliente(admin)
    r = client.post(
        "/api/shift-patterns/",
        {
            "name": "Jornada flexible",
            "segments": [{"start": "08:00", "end": "16:00"}],
            "flexible": True,
        },
        format="json",
    )
    assert r.status_code == 201, r.content
    assert r.json()["flexible"] is True
    r = client.patch(
        f"/api/shift-patterns/{r.json()['id']}/",
        {"flexible": False},
        format="json",
    )
    assert r.status_code == 200, r.content
    assert r.json()["flexible"] is False


def test_por_defecto_una_plantilla_no_es_flexible(company, admin):
    client = cliente(admin)
    r = client.post(
        "/api/shift-patterns/",
        {"name": "Mañana", "segments": [{"start": "08:00", "end": "16:00"}]},
        format="json",
    )
    assert r.status_code == 201, r.content
    assert r.json()["flexible"] is False


def test_el_turno_del_cuadrante_dice_si_es_flexible(company, admin, worker):
    turno(company, worker, plantilla(company, flexible=True))
    client = cliente(admin)
    r = client.get("/api/shifts/", {"from": "2026-12-01", "to": "2026-12-01"})
    assert r.status_code == 200, r.content
    filas = r.json()
    filas = filas.get("results", filas) if isinstance(filas, dict) else filas
    assert [f["flexible"] for f in filas] == [True]
