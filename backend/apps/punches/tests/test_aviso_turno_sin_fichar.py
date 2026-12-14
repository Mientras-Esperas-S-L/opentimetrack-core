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
from apps.punches.models import Punch, PunchInterval, PunchReminder, PunchType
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


# =============================================== casos raros (bucle, vuelta 3)


@freeze_time(MIERCOLES_POR_LA_MANANA)
def test_en_catalan_para_quien_lo_tiene_puesto(company, people):
    worker = people["worker"]
    with tenant_context(company.id):
        worker.locale = "ca"
        worker.save(update_fields=["locale"])
    turno(company, worker)
    mandar(company)
    correo = mail.outbox[0]
    assert correo.subject == "El teu torn del 01/12/2026 no té fitxatges"
    assert "La meva jornada" in correo.body


@freeze_time(MIERCOLES_POR_LA_MANANA)
def test_sin_correo_va_solo_al_movil_y_no_revienta(company, people):
    from unittest import mock

    worker = people["worker"]
    with tenant_context(company.id):
        type(worker).objects.filter(pk=worker.pk).update(email="")
    turno(company, worker)
    with mock.patch("apps.notifications.push.send_push") as push:
        assert mandar(company) == 1
    assert mail.outbox == []
    assert push.call_count == 1
    assert push.call_args.kwargs["personal"] is True
    assert push.call_args.kwargs["url"] == "/mi-jornada"


@freeze_time(MIERCOLES_POR_LA_MANANA)
def test_si_falla_el_envio_no_se_reintenta_cada_cinco_minutos(company, people):
    """Que el servidor de correo caiga no debe convertir el aviso único en uno por
    vuelta: queda anotado como enviado igual que los otros recordatorios."""
    from unittest import mock

    turno(company, people["worker"])
    with mock.patch("apps.notifications.push.send_push", side_effect=RuntimeError("caído")):
        mandar(company)
    with freeze_time("2026-12-02 07:05:00"):
        assert avisos(company) == []


@freeze_time(MIERCOLES_POR_LA_MANANA)
def test_quien_ya_no_esta_activo_no_lo_recibe(company, people):
    worker = people["worker"]
    turno(company, worker)
    with tenant_context(company.id):
        worker.is_active = False
        worker.save(update_fields=["is_active"])
    assert avisos(company) == []


@freeze_time(MIERCOLES_POR_LA_MANANA)
def test_la_asesoria_no_recibe_avisos_aunque_tenga_turno(company, people):
    with tenant_context(company.id):
        asesora = User.objects.create_user(
            email="ase@example.com", password=PASSWORD, tenant=company, role=Role.ADVISOR
        )
    turno(company, asesora)
    assert [a.employee for a in avisos(company)] == []


def test_en_canarias_la_ventana_de_descanso_es_la_suya(company, people):
    """A las 07:30 de Madrid son las 06:30 en Canarias: todavía descansa."""
    from apps.users.models import Workplace

    worker = people["worker"]
    with tenant_context(company.id):
        canarias = Workplace.objects.create(
            tenant=company, name="Las Palmas", time_zone="Atlantic/Canary"
        )
        worker.workplace = canarias
        worker.save(update_fields=["workplace"])
    turno(company, worker)
    with freeze_time("2026-12-02 06:30:00"):
        assert avisos(company) == []
    with freeze_time("2026-12-02 07:30:00"):
        assert len(avisos(company)) == 1


def test_el_recordatorio_de_entrada_del_dia_y_el_aviso_del_siguiente_conviven(company, people):
    """El martes se le recordó fichar la entrada; el miércoles, el aviso del turno.
    Uno no tapa al otro: son tipos distintos con su propia fila."""
    worker = people["worker"]
    turno(company, worker)
    with freeze_time("2026-12-01 08:20:00"):  # 09:20 en Madrid, sin entrada
        mandar(company)
    entrada = len(mail.outbox)
    assert entrada >= 1
    with freeze_time(MIERCOLES_POR_LA_MANANA):
        mandar(company)
    assert len(mail.outbox) == entrada + 1
    assert mail.outbox[-1].subject == "Tu turno del 01/12/2026 no tiene fichajes"


@freeze_time(MIERCOLES_POR_LA_MANANA)
def test_dos_turnos_sin_fichar_dos_avisos_y_cada_uno_una_vez(company, people):
    worker = people["worker"]
    turno(company, worker, day=MARTES)
    turno(company, worker, day=date(2026, 11, 30))
    assert mandar(company) == 2
    assert sorted(m.subject for m in mail.outbox) == [
        "Tu turno del 01/12/2026 no tiene fichajes",
        "Tu turno del 30/11/2026 no tiene fichajes",
    ]
    assert mandar(company) == 0


def test_cada_empresa_lo_suyo(company, people):
    """Dos empresas: el aviso de una no sale con la otra ni con su fecha de activación."""
    otra = Tenant.objects.create(name="Other Ltd", tax_id="B22222222", time_zone="Europe/Madrid")
    # La otra lo activó hoy: su turno de ayer no se avisa.
    otra.missed_shifts_since = datetime(2026, 12, 2, 6, 0, tzinfo=UTC)
    otra.save(update_fields=["missed_shifts_since"])
    with tenant_context(otra.id):
        pepe = User.objects.create_user(email="pepe@example.com", password=PASSWORD, tenant=otra)
    turno(otra, pepe)
    turno(company, people["worker"])
    with freeze_time(MIERCOLES_POR_LA_MANANA):
        assert [a.employee for a in avisos(company)] == [people["worker"]]
        assert avisos(otra) == []


# ================ el recordatorio de entrada, con horario fijo (bucle, vuelta 4)
#
# Un horario fijo se pinta para todo el año: hay turno en Navidad y en las
# vacaciones. El recordatorio de entrada no miraba ni festivos ni ausencias, y
# avisaba de fichar a quien estaba de vacaciones.

#: Martes a las 09:20 de Madrid: el turno de 09:00 empezó y no hay entrada.
MARTES_EMPEZADO = "2026-12-01 08:20:00"


def entradas(company):
    from apps.punches.reminders import reminders_due

    with tenant_context(company.id):
        return [r for r in reminders_due(company) if r.kind == PunchReminder.Kind.CLOCK_IN]


@freeze_time(MARTES_EMPEZADO)
def test_sin_nada_se_recuerda_fichar_la_entrada(company, people):
    turno(company, people["worker"])
    assert [r.employee for r in entradas(company)] == [people["worker"]]


@freeze_time(MARTES_EMPEZADO)
def test_en_festivo_no_se_recuerda_fichar(company, people):
    from apps.tenants.holidays import PublicHoliday

    turno(company, people["worker"])
    with tenant_context(company.id):
        PublicHoliday.objects.create(tenant=company, day=MARTES, name="Fiesta")
    assert entradas(company) == []


@freeze_time(MARTES_EMPEZADO)
def test_de_vacaciones_no_se_recuerda_fichar(company, people):
    turno(company, people["worker"])
    with tenant_context(company.id):
        Absence.objects.create(
            tenant=company,
            employee=people["worker"],
            status=AbsenceStatus.APPROVED,
            start_date=date(2026, 11, 30),
            end_date=date(2026, 12, 4),
        )
    assert entradas(company) == []


@freeze_time(MARTES_EMPEZADO)
def test_con_las_vacaciones_solo_pedidas_si_se_recuerda(company, people):
    turno(company, people["worker"])
    with tenant_context(company.id):
        Absence.objects.create(
            tenant=company,
            employee=people["worker"],
            status=AbsenceStatus.PENDING,
            start_date=MARTES,
            end_date=MARTES,
        )
    assert len(entradas(company)) == 1


def test_durante_un_permiso_por_horas_no_y_al_acabar_si(company, people):
    from datetime import time

    turno(company, people["worker"])
    with tenant_context(company.id):
        Absence.objects.create(
            tenant=company,
            employee=people["worker"],
            status=AbsenceStatus.APPROVED,
            start_date=MARTES,
            end_date=MARTES,
            start_time=time(9, 0),
            end_time=time(11, 0),
        )
    with freeze_time(MARTES_EMPEZADO):  # 09:20, en el médico
        assert entradas(company) == []
    with freeze_time("2026-12-01 10:30:00"):  # 11:30, ya tendría que estar
        assert len(entradas(company)) == 1


@freeze_time(MARTES_EMPEZADO)
def test_el_festivo_local_de_otro_centro_no_lo_libra(company, people):
    from apps.tenants.holidays import PublicHoliday
    from apps.users.models import Workplace

    turno(company, people["worker"])
    with tenant_context(company.id):
        otro = Workplace.objects.create(tenant=company, name="Otro")
        PublicHoliday.objects.create(tenant=company, day=MARTES, name="Local", workplace=otro)
    assert len(entradas(company)) == 1


# ======================= el recordatorio de salida, con horario flexible
#
# Turno de 09:00 a 17:00 (Madrid). Quien entra tarde y sigue trabajando no
# recibe el aviso de cerrar la jornada hasta que lleva sus ocho horas.


def salidas(company):
    from apps.punches.reminders import reminders_due

    with tenant_context(company.id):
        return [r for r in reminders_due(company) if r.kind == PunchReminder.Kind.CLOCK_OUT]


def entrada_a(company, person, hora_utc):
    with tenant_context(company.id):
        Punch.objects.create(
            tenant=company,
            employee=person,
            punch_type=PunchType.IN,
            timestamp=datetime(2026, 12, 1, *hora_utc, tzinfo=UTC),
        )


def test_quien_entro_a_su_hora_recibe_el_aviso_de_salida_al_acabar(company, people):
    turno(company, people["worker"])
    entrada_a(company, people["worker"], (8, 0))  # 09:00
    with freeze_time("2026-12-01 15:55:00"):  # 16:55
        assert salidas(company) == []
    with freeze_time("2026-12-01 16:05:00"):  # 17:05
        assert len(salidas(company)) == 1


def test_quien_entro_tarde_no_recibe_el_aviso_hasta_cumplir_sus_horas(company, people):
    turno(company, people["worker"])
    entrada_a(company, people["worker"], (9, 30))  # 10:30
    with freeze_time("2026-12-01 16:05:00"):  # 17:05, lleva 6 h 35 min
        assert salidas(company) == []
    with freeze_time("2026-12-01 17:35:00"):  # 18:35, ya lleva más de ocho
        assert len(salidas(company)) == 1


def test_quien_se_fue_sin_fichar_recibe_el_aviso_igual(company, people):
    """Entró a las 9, se fue a las 14 sin fichar: la jornada abierta sigue
    sumando y a las 17:00 ya son ocho horas."""
    turno(company, people["worker"])
    entrada_a(company, people["worker"], (8, 0))
    with freeze_time("2026-12-01 16:05:00"):
        assert len(salidas(company)) == 1


# ============================ vuelta 6: los ajustes de una empresa flexible


def _margen_de_entrada(company, minutos):
    from apps.tenants.rules import WorkingTimeRules

    with tenant_context(company.id):
        reglas = WorkingTimeRules.for_company(company)
        reglas.entry_tolerance_minutes = minutos
        reglas.save()


def test_con_dos_horas_de_margen_la_entrada_se_recuerda_a_las_once(company, people):
    _margen_de_entrada(company, 120)
    turno(company, people["worker"])  # 09:00
    with freeze_time("2026-12-01 09:30:00"):  # 10:30
        assert entradas(company) == []
    with freeze_time("2026-12-01 10:05:00"):  # 11:05
        assert len(entradas(company)) == 1


def test_en_la_pausa_no_se_pide_cerrar_la_jornada(company, people):
    """Entró a las 9 y está en la pausa a las 17:05: no le faltan horas, pero la
    pausa no cuenta como trabajo. Hasta que no las cumple no se le molesta."""
    turno(company, people["worker"])
    entrada_a(company, people["worker"], (8, 0))
    with tenant_context(company.id):
        Punch.objects.create(
            tenant=company,
            employee=people["worker"],
            punch_type=PunchType.IN,
            interval=PunchInterval.BREAK,
            timestamp=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        )
    with freeze_time("2026-12-01 16:05:00"):
        assert salidas(company) == []


def test_la_jornada_partida_cuenta_las_horas_sin_la_pausa(company, people):
    """Turno 09-13 y 16-20 (ocho horas). Entra a las 9, sale a comer a las 13 y
    vuelve a las 16: a las 20:05 ya lleva sus ocho y sigue abierta."""
    turno(
        company,
        people["worker"],
        start="09:00",
        end="13:00",
    )
    with tenant_context(company.id):
        from apps.shifts.models import Shift

        Shift.objects.filter(employee=people["worker"]).update(
            segments=[{"start": "09:00", "end": "13:00"}, {"start": "16:00", "end": "20:00"}]
        )
        for tipo, hora in (
            (PunchType.IN, 8),
            (PunchType.OUT, 12),
            (PunchType.IN, 15),
        ):
            Punch.objects.create(
                tenant=company,
                employee=people["worker"],
                punch_type=tipo,
                timestamp=datetime(2026, 12, 1, hora, 0, tzinfo=UTC),
            )
    with freeze_time("2026-12-01 18:30:00"):  # 19:30, lleva 7 h 30
        assert salidas(company) == []
    with freeze_time("2026-12-01 19:05:00"):  # 20:05
        assert len(salidas(company)) == 1


@freeze_time(MIERCOLES_POR_LA_MANANA)
def test_el_aviso_del_dia_siguiente_en_gallego(company, people):
    worker = people["worker"]
    with tenant_context(company.id):
        worker.locale = "gl"
        worker.save(update_fields=["locale"])
    turno(company, worker)
    mandar(company)
    assert mail.outbox[0].subject == "A túa quenda do 01/12/2026 non ten fichaxes"
    assert "A miña xornada" in mail.outbox[0].body
