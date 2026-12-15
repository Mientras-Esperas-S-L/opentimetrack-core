"""Overtime, surfaced as an exception and ruled on by a manager.

The reconciliation already knows which days ran into overtime. This is the
other half: a manager looks at those days and records whether the overtime was
authorised, and how it settles --- paid, or given back in rest within four
months (art. 35.1). The punches never change; the decision is a classification
laid on top, which is how a company handles overtime without hiding it or
letting it inflate.

A decision covers one person and one day. It reopens when the figure moves: a
later correction can change how much overtime a day really held, and a ruling
about thirty minutes must not stand as authorising two hours.
"""

from __future__ import annotations

from datetime import date, timedelta

from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps import legal
from apps.common.dst import change_across
from apps.common.exceptions import BusinessRuleError
from apps.common.four_eyes import refuse_self_decision
from apps.punches.models import OvertimeDecision, OvertimeSettlement, Punch


def pending_overtime(*, company, first: date, last: date, scope=None) -> list[dict]:
    """Days with unresolved overtime, for the people in `scope`.

    A day counts when it was rostered, ran past the plan plus its margin, and
    either has no decision or has one for a different figure than it now holds.
    Days worked with no shift at all are a different question --- why did they
    work unplanned --- and not overtime to authorise, so they stay out.
    """
    from apps.shifts.models import Shift
    from apps.shifts.services import day_reconciliation

    # La cadena entera: `employee.tzinfo` mira el centro, y el centro sin zona
    # propia cae en su empresa. Con `select_related("employee")` a secas seguían
    # saliendo dos consultas por persona y día, las del centro y la empresa.
    shifts = Shift.objects.filter(day__gte=first, day__lte=last).select_related(
        "employee__workplace__tenant", "employee__tenant", "pattern"
    )
    if scope is not None:
        shifts = shifts.filter(employee__in=scope)

    decided = {
        (d.employee_id, d.day): d
        for d in OvertimeDecision.objects.filter(day__gte=first, day__lte=last)
    }

    # Quién tiene la condición de trabajador nocturno, que es lo que el art.
    # 36.1 usa para prohibirle las horas extra: «los trabajadores nocturnos no
    # podrán realizar horas extraordinarias».
    #
    # El producto ya sabía decirlo ---`holds_night_worker_status`, y el cuadrante
    # lo avisa--- pero esta cola no se lo preguntaba nunca. O sea que el aviso
    # del cuadrante mencionaba «una prohibición de horas extra» y luego se
    # autorizaban aquí sin que nada la nombrara. Se dice donde se decide.
    #
    # Con los turnos que ya están cargados arriba, así que no cuesta consultas:
    # la respuesta declarada por la empresa se lee del campo, y solo el
    # «automático» necesita mirar el cuadrante.
    night = legal.for_company(company).night
    por_persona: dict = {}
    for shift in shifts:
        por_persona.setdefault(shift.employee_id, []).append(shift)
    nocturnos = {
        employee_id: roster[0].employee.holds_night_worker_status(night, roster)
        for employee_id, roster in por_persona.items()
    }

    # Los fichajes de la ventana, de una vez y repartidos por persona y día
    # **local suyo**. Antes era una consulta por día y persona ---doscientas
    # cuarenta y una en un mes de una empresa de veinte--- y esto lo pide la
    # pantalla de decisiones cada vez que se abre.
    #
    # El día es el de su centro, no el de la empresa: una oficina en Madrid y
    # otra en Las Palmas van una hora aparte, y esa hora decide si un fichaje
    # cae en un día o en el anterior.

    turnos = list(shifts.order_by("employee_id", "day"))
    por_dia: dict = {}
    if turnos:
        gente = {turno.employee_id: turno.employee for turno in turnos}
        primero = min(turno.day for turno in turnos)
        ultimo = max(turno.day for turno in turnos)
        eventos = Punch.objects.filter(
            employee_id__in=gente,
            is_active=True,
            timestamp__date__gte=primero - timedelta(days=1),
            timestamp__date__lte=ultimo + timedelta(days=1),
        ).order_by("timestamp")
        # Por jornadas y no por el día local de cada fichaje: la salida de un
        # turno de noche cae al día siguiente que su entrada, y agrupando así
        # las horas de la noche no aparecían en ninguno de los dos ---ni como
        # extras ni como nada---. Se asigna por persona porque la atribución
        # necesita ver la secuencia de cada una, no la de todas mezcladas.
        from apps.punches.workday import assign_workdays
        from apps.tenants.rules import WorkingTimeRules

        tope = WorkingTimeRules.for_company(company).max_open_hours
        de_cada_uno: dict[int, list] = {}
        for evento in eventos:
            de_cada_uno.setdefault(evento.employee_id, []).append(evento)

        for employee_id, suyos in de_cada_uno.items():
            quien = gente[employee_id]
            de_quien = assign_workdays(suyos, quien, max_open_hours=tope)
            for evento in suyos:
                jornada = de_quien.get(evento.id)
                if jornada is not None:
                    por_dia.setdefault((employee_id, jornada), []).append(evento)

    rows = []
    for shift in turnos:
        recon = day_reconciliation(
            employee=shift.employee,
            company=company,
            day=shift.day,
            shift=shift,
            events=por_dia.get((shift.employee_id, shift.day), []),
        )
        if recon.overtime_minutes <= 0:
            continue

        cambio = 0
        quien = shift.employee
        suyos = por_dia.get((shift.employee_id, shift.day), [])
        if suyos:
            cambio = change_across(suyos[0].timestamp, suyos[-1].timestamp, quien)
        decision = decided.get((shift.employee_id, shift.day))
        if decision is not None and decision.minutes == recon.overtime_minutes:
            continue  # already ruled on, for this same figure
        rows.append(
            {
                "employee": str(shift.employee_id),
                "employee_name": shift.employee.get_full_name(),
                "day": shift.day.isoformat(),
                "minutes": recon.overtime_minutes,
                "worked_minutes": recon.worked_minutes,
                "expected_minutes": recon.expected_minutes,
                # A stale decision travels with the row so the screen can say
                # "you authorised 30, it is now 120" instead of looking new.
                "previous": decision.as_summary() if decision else None,
                # Viaja con la fila por lo mismo: quien decide lo necesita **al
                # decidir**, y una segunda consulta significa que nadie lo mira.
                "night_worker": nocturnos.get(shift.employee_id, False),
                # Los minutos que el reloj se movió durante el turno. Cero los
                # 363 días normales del año.
                #
                # La noche que los relojes se atrasan, toda la plantilla de
                # noche aparece aquí con sesenta minutos de horas extra, y quien
                # tiene que autorizarlas veía una docena de filas idénticas sin
                # ningún motivo a la vista. La cifra es correcta ---esa gente
                # trabajó nueve horas de verdad, y la ley va por el tiempo
                # efectivamente trabajado--- pero decidir sobre ella sin saber de
                # dónde sale no es decidir.
                #
                # Qué se hace con esa hora ---pagarla, compensarla, o que el
                # convenio diga que la noche cuenta por su nominal--- es de la
                # empresa. El producto pone el dato al lado del número.
                "clock_change_minutes": cambio,
            }
        )
    return rows


def overtime_used(*, employee, company, day: date | None = None) -> dict:
    """Cuántas horas extra lleva esa persona en el año, contra el tope legal.

    El tope del art. 35.2 —ochenta al año salvo mejora del convenio— estaba en
    los ajustes desde el principio y **no lo leía nadie**: ni el cuadrante, ni la
    cola, ni el informe. Una empresa podía pasarse con este producto delante sin
    que nada la avisara, que es justo lo que la herramienta existe para evitar.

    Cuenta lo que la ley manda contar, que no es todo:

    - Solo lo **autorizado**. Un día pendiente de resolver todavía no es hora
      extra: puede acabar no autorizado.
    - **Las compensadas con descanso no computan** (art. 35.2). Es la razón de
      que la decisión guarde cómo se salda, y lo que permite contarlo bien aquí.
    - La **fuerza mayor** tampoco (art. 35.3), y por eso no entra en el
      cómputo del día quien la marcó en el fichaje.
    """
    from apps.tenants.rules import WorkingTimeRules

    day = day or timezone.localdate()
    # El tope es anual y va por año natural. El periodo de cómputo de las
    # vacaciones puede ser otro y no se mezcla con este.
    first, last = date(day.year, 1, 1), date(day.year, 12, 31)

    decisions = OvertimeDecision.objects.filter(
        employee=employee,
        day__gte=first,
        day__lte=last,
        status=OvertimeDecision.Status.AUTHORISED,
    ).exclude(settlement=OvertimeSettlement.REST)

    minutes = sum(d.minutes for d in decisions)
    cap = WorkingTimeRules.for_company(company).annual_overtime_hours
    return {
        "year": day.year,
        "minutes": minutes,
        "hours": round(minutes / 60, 1),
        "cap_hours": cap,
        "over_the_cap": cap > 0 and minutes > cap * 60,
    }


def decide_overtime(
    *,
    employee,
    company,
    day: date,
    decided_by,
    authorise: bool,
    settlement: str = "",
    note: str = "",
) -> OvertimeDecision:
    """Record a ruling on a day's overtime. Never touches the punches.

    Reads the overtime from the record at the moment of deciding, not from
    whatever the screen last showed: the figure that gets authorised is the one
    that is true when somebody says yes.
    """
    from apps.shifts.services import day_reconciliation

    recon = day_reconciliation(employee=employee, company=company, day=day)
    if recon.overtime_minutes <= 0:
        raise BusinessRuleError(
            code="no_overtime",
            message=_("That day has no overtime to rule on."),
        )

    if authorise and not settlement:
        # Art. 3.f: authorised overtime has to say how it settles. Authorising
        # without saying is authorising half the fact.
        raise BusinessRuleError(
            code="settlement_required",
            message=_("Say whether the overtime is paid or compensated with rest."),
        )

    alone = refuse_self_decision(
        subject=employee, decider=decided_by, company=company, what=_("overtime")
    )

    decision, _created = OvertimeDecision.objects.update_or_create(
        tenant=company,
        employee=employee,
        day=day,
        defaults={
            "minutes": recon.overtime_minutes,
            "status": (
                OvertimeDecision.Status.AUTHORISED
                if authorise
                else OvertimeDecision.Status.REJECTED
            ),
            "settlement": settlement if authorise else "",
            "note": note,
            "decided_by": decided_by,
            "decided_alone": alone,
        },
    )
    return decision


def overtime_window(day: date | None = None) -> tuple[date, date]:
    """The default window a manager reviews: the month up to today.

    Overtime is looked at after it happens --- you cannot authorise a day that
    has not been worked --- so the window ends today and reaches back a month.
    """
    day = day or timezone.localdate()
    return day - timedelta(days=31), day
