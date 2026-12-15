"""Turnos del cuadrante que terminaron sin un solo fichaje.

El aviso a la persona («tu turno ha empezado y no has fichado») sale mientras el
turno dura. Cuando acaba sin que nadie fichara, ese aviso ya no sirve de nada y
lo que queda es una pregunta para administración: ¿qué pasó ese día? Hasta ahora
nada lo listaba, y el cuadrante seguía diciendo que esa persona trabajaba.

Tres salidas, y solo una deja fila aquí:

- **Registrar la ausencia** que corresponda. Va por el camino de las ausencias,
  con su aprobación y sus cuatro ojos.
- **Añadir el fichaje olvidado.** Va por el de las correcciones (art. 4.b): la
  empresa lo propone, la persona lo acepta o lo discute, y queda en el historial.
- **Dejarlo como falta sin justificar.** Esa es la decisión que guarda
  `MissedShiftDecision`, y se le avisa a la persona.

Mientras una ausencia o una propuesta de fichaje están en trámite, el turno no
sale: ya está en su propia cola. Si se rechazan o se retiran, vuelve.

Nada de esto escribe un fichaje. Igual que las horas extra, es una lectura del
cuadrante contra el registro, y una decisión puesta encima.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.common.exceptions import BusinessRuleError
from apps.common.four_eyes import refuse_self_decision
from apps.punches.models import MissedShiftDecision, Punch

#: Hasta cuánto hacia atrás se mira. Un turno sin resolver no caduca por sí solo,
#: pero leer un año de cuadrante cada vez que se abre «Por decidir» no tiene
#: sentido: tres meses sobran para que alguien lo vea.
LOOK_BACK_DAYS = 92

#: Holgura alrededor del turno para reconocer una propuesta de fichaje que es
#: suya. La propuesta lleva la hora del turno, o una cercana.
PROPOSAL_MARGIN = timedelta(hours=4)


def missed_window(company, now=None) -> tuple[date, date]:
    """Los días que se miran: desde que se activó, y como mucho tres meses.

    El día anterior a la activación entra en la ventana porque un turno de noche
    que empezó ese día puede terminar después; el filtro fino por instante se
    hace luego, turno a turno.
    """
    now = now or timezone.now()
    today = now.astimezone(company.tzinfo).date()
    since = company.missed_shifts_since.astimezone(company.tzinfo).date() - timedelta(days=1)
    return max(since, today - timedelta(days=LOOK_BACK_DAYS)), today


def pending_missed_shifts(*, company, scope=None, first=None, last=None, now=None) -> list[dict]:
    """Los turnos ya terminados sin ningún fichaje, por resolver.

    Un turno entra si se cumple todo esto:

    - Terminó, contando el margen de salida, en la hora de su centro. El de noche
      (22:00-06:00) termina al día siguiente, y hasta entonces no sale.
    - Terminó **después** de `company.missed_shifts_since`. Lo de antes no.
    - No hay ningún fichaje en su jornada. Los fichajes se reparten por jornada,
      no por día natural: la entrada de las 22:00 cuenta en el día del turno
      aunque la salida caiga al siguiente.
    - La persona estaba contratada ese día. Quien se dio de baja en la empresa o
      está fuera de temporada no sale.
    - No es festivo en su centro.
    - No tiene una ausencia aprobada que le pare el día entero, ni permisos por
      horas aprobados que cubran todo el turno.
    - No hay nada en trámite: ni una ausencia pendiente ese día, ni una propuesta
      de añadir un fichaje esperando a alguien.
    - No está ya anotado como falta sin justificar.

    Un turno reasignado no necesita regla: al reasignarlo pasa a la otra persona,
    y quien lo tenía ya no tiene turno ese día.
    """
    from apps.absences.models import Absence, AbsenceStatus
    from apps.punches.corrections import CorrectionKind, CorrectionStatus, PunchCorrection
    from apps.shifts.models import Shift
    from apps.tenants.rules import WorkingTimeRules

    now = now or timezone.now()
    window_first, window_last = missed_window(company, now)
    first = max(first, window_first) if first else window_first
    last = min(last, window_last) if last else window_last
    if first > last:
        return []

    rules = WorkingTimeRules.for_company(company)
    exit_tol = timedelta(minutes=rules.exit_tolerance_minutes)
    since = company.missed_shifts_since

    shifts = Shift.objects.filter(tenant=company, day__gte=first, day__lte=last).select_related(
        "employee__workplace__tenant", "employee__tenant"
    )
    if scope is not None:
        shifts = shifts.filter(employee__in=scope)

    # Primero lo que no cuesta consultas: que haya terminado, que sea de después
    # de la activación y que la persona estuviera contratada.
    candidates = []
    for shift in shifts.order_by("day", "employee_id"):
        zone = shift.employee.tzinfo
        ends = shift.ends_at.replace(tzinfo=zone)
        if ends + exit_tol > now or ends <= since:
            continue
        if not shift.employee.is_engaged_on(shift.day):
            continue
        candidates.append(shift)
    if not candidates:
        return []

    people = {shift.employee_id: shift.employee for shift in candidates}
    first_day = min(shift.day for shift in candidates)
    last_day = max(shift.day for shift in candidates)

    decided = set(
        MissedShiftDecision.objects.filter(
            tenant=company, employee_id__in=people, day__gte=first_day, day__lte=last_day
        ).values_list("employee_id", "day")
    )

    justified = _justified(company, candidates, rules)

    # Las ausencias pendientes, de cualquier tipo, ya están en su cola.
    covered = _absence_days(
        Absence.objects.filter(
            tenant=company, employee_id__in=people, status=AbsenceStatus.PENDING
        ),
        first_day,
        last_day,
    )

    # Propuestas de añadir un fichaje que esperan a alguien.
    proposals: dict[int, list] = {}
    for employee_id, when in PunchCorrection.objects.filter(
        tenant=company,
        employee_id__in=people,
        kind=CorrectionKind.ADD,
        status__in=[CorrectionStatus.PENDING, CorrectionStatus.AWAITING_EMPLOYEE],
        proposed_timestamp__isnull=False,
    ).values_list("employee_id", "proposed_timestamp"):
        proposals.setdefault(employee_id, []).append(when)

    rows = []
    for shift in candidates:
        key = (shift.employee_id, shift.day)
        if key in justified or key in covered or key in decided:
            continue
        zone = shift.employee.tzinfo
        starts = shift.starts_at.replace(tzinfo=zone)
        ends = shift.ends_at.replace(tzinfo=zone)
        if any(
            starts - PROPOSAL_MARGIN <= when <= ends + PROPOSAL_MARGIN
            for when in proposals.get(shift.employee_id, ())
        ):
            continue
        rows.append(_row(shift, starts, ends))
    return rows


def _justified(company, shifts, rules) -> set:
    """De esos turnos, los pares (persona, día) que no son una falta.

    Lo que lo justifica, ya resuelto y no en trámite:

    - algún fichaje en su jornada;
    - festivo en el centro en que estaba ese día;
    - una ausencia aprobada que para el día entero;
    - permisos por horas aprobados que, juntos, cubren todos los tramos del turno.
      Uno que cubre solo una parte no: esa parte se fue, pero el resto faltaba.

    Lo usan la cola y la lista de faltas anotadas, para que las dos respondan lo
    mismo a la misma pregunta.
    """
    from apps.absences.models import STOPS_THE_WHOLE_DAY, Absence, AbsenceStatus
    from apps.tenants.holidays import holidays_by_workplace, holidays_for
    from apps.users.workplace_history import workplaces_by_person

    if not shifts:
        return set()
    people = {shift.employee_id: shift.employee for shift in shifts}
    first_day = min(shift.day for shift in shifts)
    last_day = max(shift.day for shift in shifts)

    justified = _worked_days(people, first_day, last_day, rules)

    by_workplace = holidays_by_workplace(first_day, last_day)
    by_person = workplaces_by_person(list(people.values()), first_day, last_day)
    for pk, person in people.items():
        justified.update(
            (pk, day) for day in holidays_for(person, first_day, last_day, by_workplace, by_person)
        )

    approved = Absence.objects.filter(
        tenant=company, employee_id__in=people, status=AbsenceStatus.APPROVED
    )
    justified |= _absence_days(approved.filter(STOPS_THE_WHOLE_DAY), first_day, last_day)

    by_hours: dict = {}
    for absence in approved.filter(
        start_time__isnull=False,
        end_time__isnull=False,
        start_date__lte=last_day,
        end_date__gte=first_day,
    ):
        day = max(absence.start_date, first_day)
        while day <= min(absence.end_date, last_day):
            by_hours.setdefault((absence.employee_id, day), []).append(
                (_minutes(absence.start_time), _minutes(absence.end_time))
            )
            day += timedelta(days=1)
    for shift in shifts:
        key = (shift.employee_id, shift.day)
        if key in by_hours and _hours_cover(shift.segments, by_hours[key]):
            justified.add(key)
    return justified


def _absence_days(absences, first_day: date, last_day: date) -> set:
    """Los pares (persona, día) que tocan esas ausencias dentro del tramo."""
    days: set = set()
    for absence in absences.filter(start_date__lte=last_day, end_date__gte=first_day):
        day = max(absence.start_date, first_day)
        while day <= min(absence.end_date, last_day):
            days.add((absence.employee_id, day))
            day += timedelta(days=1)
    return days


def _minutes(when) -> int:
    return when.hour * 60 + when.minute


def _hours_cover(segments, ranges) -> bool:
    """Si todos los tramos del turno caben en los permisos de ese día."""
    for segment in segments:
        start = _minutes(datetime.strptime(segment["start"], "%H:%M").time())
        end = _minutes(datetime.strptime(segment["end"], "%H:%M").time())
        if end <= start:
            # Cruza la medianoche: un permiso por horas no pasa de un día al otro.
            return False
        reached = start
        for low, high in sorted(ranges):
            if low <= reached < high:
                reached = high
        if reached < end:
            return False
    return True


def _worked_days(people: dict, first_day: date, last_day: date, rules) -> set:
    """Los pares (persona, jornada) con algún fichaje vigente.

    Los fichajes se reparten por jornada, con un día de margen a cada lado,
    porque la jornada de la víspera puede meterse en el primero.
    """
    from apps.punches.workday import assign_workdays

    punches = Punch.objects.filter(
        employee_id__in=people,
        is_active=True,
        timestamp__date__gte=first_day - timedelta(days=1),
        timestamp__date__lte=last_day + timedelta(days=2),
    ).order_by("timestamp")
    per_person: dict = {}
    for punch in punches:
        per_person.setdefault(punch.employee_id, []).append(punch)
    worked: set = set()
    for employee_id, theirs in per_person.items():
        days = assign_workdays(theirs, people[employee_id], max_open_hours=rules.max_open_hours)
        worked.update((employee_id, day) for day in days.values())
    return worked


def _row(shift, starts: datetime, ends: datetime) -> dict:
    return {
        "employee": str(shift.employee.id),
        "employee_name": shift.employee.get_full_name(),
        "day": shift.day.isoformat(),
        "segments": shift.segments,
        "expected_minutes": shift.minutes,
        # Con zona, para que la pantalla proponga el fichaje olvidado a la hora
        # buena aunque quien mira esté en otro huso.
        "starts_at": starts.isoformat(),
        "ends_at": ends.isoformat(),
        "crosses_midnight": ends.date() != shift.day,
        "time_zone": getattr(starts.tzinfo, "key", ""),
    }


def unjustified_missed_shifts(*, company, scope=None, first=None, last=None) -> list[dict]:
    """Las faltas sin justificar ya anotadas, para poder deshacerlas.

    Cada una dice si todavía cuadra con el registro (`still_missed`). Una falta
    anotada no impide que después se apruebe la corrección de la persona o una
    baja médica con fecha de ese día: entonces el día tiene fichajes o queda
    justificado, y la falta escrita ya no es verdad. Lo mismo si el turno se
    borró o pasó a otra persona, o el día se declaró festivo. No se borra sola ---es una
    decisión de alguien, con su rastro---, pero se señala para que se deshaga.
    """
    from apps.shifts.models import Shift
    from apps.tenants.rules import WorkingTimeRules

    first_day, last_day = missed_window(company)
    decisions = list(
        MissedShiftDecision.objects.filter(
            tenant=company, day__gte=first or first_day, day__lte=last or last_day
        )
        .select_related("employee__workplace__tenant", "employee__tenant", "decided_by")
        .order_by("-day", "employee__first_name")
    )
    if scope is not None:
        allowed = set(scope.values_list("pk", flat=True))
        decisions = [d for d in decisions if d.employee_id in allowed]
    if not decisions:
        return []

    wanted = {(d.employee_id, d.day) for d in decisions}
    shifts = [
        shift
        for shift in Shift.objects.filter(
            tenant=company,
            employee_id__in={pk for pk, _ in wanted},
            day__gte=min(day for _, day in wanted),
            day__lte=max(day for _, day in wanted),
        ).select_related("employee__workplace__tenant", "employee__tenant")
        if (shift.employee_id, shift.day) in wanted
    ]
    with_shift = {(shift.employee_id, shift.day) for shift in shifts}
    justified = _justified(company, shifts, WorkingTimeRules.for_company(company))

    return [
        {
            "employee": str(d.employee.id),
            "employee_name": d.employee.get_full_name(),
            "day": d.day.isoformat(),
            "note": d.note,
            "decided_by": d.decided_by.get_full_name() if d.decided_by else "",
            "decided_alone": d.decided_alone,
            "decided_at": d.decided_at.isoformat(),
            # Sigue siendo verdad si el turno sigue ahí y nada lo justifica.
            "still_missed": (d.employee_id, d.day) in with_shift
            and (d.employee_id, d.day) not in justified,
        }
        for d in decisions
    ]


@transaction.atomic
def mark_unjustified(*, employee, company, day: date, decided_by, note: str):
    """Deja un turno sin fichar como falta sin justificar. No toca el registro.

    Comprueba contra el estado de ahora, no contra lo que pintó la pantalla: si
    entretanto alguien fichó, registró una ausencia o propuso el fichaje, ya no
    es un turno sin fichar y no hay nada que anotar.
    """
    note = (note or "").strip()
    if not note:
        raise BusinessRuleError(
            code="note_required",
            message=_("Say why the shift is recorded as an unjustified absence."),
        )

    from apps.users.models import User

    pending = pending_missed_shifts(
        company=company,
        scope=User.objects.filter(tenant=company, pk=employee.pk),
        first=day,
        last=day,
    )
    if not pending:
        raise BusinessRuleError(
            code="not_a_missed_shift",
            message=_("That day is not a missed shift any more. Reload the list."),
        )

    alone = refuse_self_decision(
        subject=employee, decider=decided_by, company=company, what=_("a missed shift")
    )
    # Dos personas pueden pulsar a la vez: las dos pasan la comprobación y la
    # segunda choca con la fila única. Que oiga que ya está, no un error 500.
    try:
        with transaction.atomic():
            decision = MissedShiftDecision.objects.create(
                tenant=company,
                employee=employee,
                day=day,
                note=note[:200],
                decided_by=decided_by,
                decided_alone=alone,
            )
    except IntegrityError:
        raise BusinessRuleError(
            code="already_unjustified",
            message=_("Somebody has just recorded that shift. Reload the list."),
        ) from None
    transaction.on_commit(lambda: notify_employee(decision, undone=False))
    return decision


@transaction.atomic
def undo_unjustified(*, employee, company, day: date, undone_by) -> MissedShiftDecision:
    """Quita la falta sin justificar y el turno vuelve a la cola.

    Devuelve la decisión que había, ya borrada, para que quien llame deje en la
    auditoría lo que se deshizo.
    """
    decision = (
        MissedShiftDecision.objects.select_for_update()
        .filter(tenant=company, employee=employee, day=day)
        .first()
    )
    if decision is None:
        raise BusinessRuleError(
            code="not_unjustified",
            message=_("That day is not recorded as an unjustified absence."),
        )
    refuse_self_decision(
        subject=employee, decider=undone_by, company=company, what=_("a missed shift")
    )
    decision.delete()
    transaction.on_commit(lambda: notify_employee(decision, undone=True))
    return decision


def notify_employee(decision: MissedShiftDecision, *, undone: bool) -> None:
    """Le dice a la persona que su turno se anotó como falta sin justificar, o que
    se quitó.

    Puede tener consecuencias para ella, así que tiene que saberlo y poder
    explicarse. En su idioma, no en el de quien decidió. Ni el correo ni el aviso
    al móvil pueden tumbar la decisión: si fallan, se anota en el log y ya.
    """
    import logging

    from django.template.loader import render_to_string
    from django.utils import translation
    from django.utils.translation import gettext

    from apps.common.mail import send_without_failing
    from apps.notifications.push import send_push

    log = logging.getLogger(__name__)
    person = decision.employee
    language = person.locale or person.tenant.language
    day = decision.day.strftime("%d/%m/%Y")
    try:
        with translation.override(language or None):
            if undone:
                subject = gettext("A missed shift is no longer recorded as unjustified")
                push_body = gettext(
                    "Your shift of %(day)s is no longer recorded as an unjustified absence."
                ) % {"day": day}
            else:
                subject = gettext("A shift of yours is recorded as an unjustified absence")
                push_body = gettext(
                    "Your shift of %(day)s had no clock events and is recorded as an "
                    "unjustified absence. If that is wrong, tell your company."
                ) % {"day": day}
            body = render_to_string(
                "emails/missed_shift.txt",
                {
                    "first_name": person.first_name,
                    "company": person.tenant.name,
                    "day": day,
                    "note": decision.note,
                    "decided_by": (
                        decision.decided_by.get_full_name() if decision.decided_by else ""
                    ),
                    "undone": undone,
                },
            )
        send_push(
            person,
            title=subject,
            body=push_body,
            url="/mi-jornada",
            tag=f"missed-shift-{decision.day.isoformat()}",
            personal=True,
        )
        if person.email:
            send_without_failing(
                subject=subject, message=body, to=person.email, what="a missed shift notice"
            )
    except Exception:
        log.exception("Could not tell %s about the missed shift of %s", person.pk, decision.day)
