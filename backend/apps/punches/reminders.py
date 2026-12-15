"""Nudging somebody to make a punch they forgot, without ever making it for them.

The whole design in one line: a reminder prompts the *real* act, it never
records anything. So it cannot hide a late arrival, invent an ordinary day, or
bury overtime --- the three ways an assisted system turns into the "fichaje de
horario" the law exists to stop. The most it can do is make a forgotten punch
get made, by the person, at the real time.

Two nudges, both keyed off the reconciliation between roster and record:

- **Missing entry.** A shift started, its entry margin has passed, and nothing
  is clocked. "Remember to clock in."
- **Open day.** The shift's end has passed, its exit margin with it, and the day
  is still open. "Remember to clock out when you finish." Deliberately worded to
  prompt the real exit --- which captures overtime --- rather than to suggest
  auto-closing at the planned time, which would erase it.

And one note, the day after:

- **Missed shift.** A shift ended with no clock events at all, and nothing
  covers it or is on its way to. The morning after, once, the person is told,
  so that they can ask for the correction or the absence themselves before
  somebody has to decide it for them. Same calculation as the "Sin fichar" queue
  (`apps.punches.missed`), so it never speaks about a shift the queue does not
  list: nothing before the company's `missed_shifts_since`, nothing already
  resolved or in progress.

Ran every few minutes by cron or celery-beat. `PunchReminder` is what stops it
sending the same nudge on every tick until the person finally clocks.

**It insists, a little.** A notification that arrives while the phone is in a
pocket is easy to miss, so while the punch is still overdue the nudge comes back
every `REPEAT_EVERY`, up to `TIMES` in all, and then stops. The repeats go to the
phone and the browser only: the mail goes once, because three identical mails
are noise in an inbox and the inbox is not where the nudge has to be noticed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from django.db.models import F
from django.utils import timezone

from apps.punches.models import PunchReminder
from apps.shifts.services import day_reconciliation

# Tres avisos como mucho, con diez minutos entre uno y otro. El trabajo corre
# cada cinco, así que la repetición llega a los diez o quince minutos.
TIMES = 3
REPEAT_EVERY = timedelta(minutes=10)


@dataclass(frozen=True)
class DueReminder:
    employee: object
    day: date
    kind: str  # PunchReminder.Kind
    # Cuántas veces se ha mandado ya: 0 es el primero, que también va por correo.
    already: int = 0
    # El turno, para el aviso del día siguiente: la fila de `pending_missed_shifts`.
    shift: dict | None = None


#: Hasta cuántos días atrás se avisa de un turno sin fichar. Es un aviso para el
#: día siguiente: si el trabajo estuvo parado o la persona tenía los avisos
#: apagados, no se le manda de golpe lo de la semana pasada.
MISSED_NOTICE_DAYS = 3


def reminders_due(company, now=None) -> list[DueReminder]:
    """Who, in this company, should be nudged right now, and about what.

    Reads the person's own clock: their today and their now, in their
    workplace's zone, so a shift in the Canary delegation is judged an hour
    behind Madrid. Excludes anyone who opted out, anyone reminded of that thing
    on that day less than `REPEAT_EVERY` ago or already `TIMES` times, and every
    case where the punch is not overdue yet.
    """
    from apps.shifts.models import Shift
    from apps.tenants.rules import WorkingTimeRules
    from apps.users.models import User

    now = now or timezone.now()
    rules = WorkingTimeRules.for_company(company)
    entry_tol = timedelta(minutes=rules.entry_tolerance_minutes)
    exit_tol = timedelta(minutes=rules.exit_tolerance_minutes)

    people = User.objects.workforce().filter(
        tenant=company, is_active=True, wants_punch_reminders=True
    )

    off = _days_off(company, people, now)

    due: list[DueReminder] = []
    for person in people:
        local_now = now.astimezone(person.tzinfo)
        today = local_now.date()

        # Art. 88 LOPDGDD, y en la hora de esa persona: alguien en Canarias
        # tiene su noche una hora después. Fuera de la ventana no se manda nada
        # y no se acumula --- un recordatorio de ayer no recuerda nada.
        if _asleep(local_now.time(), rules):
            continue

        # Yesterday too: a day opened last night and never closed is the
        # commonest "forgot to clock out", and at 00:30 the shift's end is on the
        # previous date. Looking only at `today` would miss it every night.
        for day in (today, today - timedelta(days=1)):
            shift = Shift.objects.filter(employee=person, day=day).select_related("pattern").first()
            if shift is None:
                continue

            recon = day_reconciliation(employee=person, company=company, day=day, shift=shift)
            planned_start = shift.starts_at.replace(tzinfo=person.tzinfo)
            planned_end = shift.ends_at.replace(tzinfo=person.tzinfo)
            # Con horario flexible el aviso de entrada sale a la hora del turno,
            # sin el margen de la empresa: ese margen es para no marcar tarde a
            # quien llega a las 8:05, y con horario flexible nadie llega tarde.
            flexible = shift.is_flexible
            entry_due = planned_start + (timedelta(0) if flexible else entry_tol)

            # Missing entry: only for today, and only inside the shift. Nagging
            # about a shift that already ended helps nobody --- that is a
            # no-show for a manager to see, not a reminder for the worker.
            # Ni en festivo ni de vacaciones: un horario fijo pintado para todo
            # el año tiene turno el día de Navidad, y quien no viene ese día no
            # se ha olvidado de nada. Tampoco mientras dura un permiso por horas.
            if (
                day == today
                and not _off_now(off, person, day, local_now)
                and recon.status == "MISSING"
                and entry_due <= local_now <= planned_end
                and (already := _times_due(person, day, PunchReminder.Kind.CLOCK_IN, now))
                is not None
            ):
                due.append(DueReminder(person, day, PunchReminder.Kind.CLOCK_IN, already))

            # Open day: the shift's end has passed and they are still clocked in.
            # Y ya llevan sus horas: con horario flexible, quien entró a las 9:30
            # en un turno de 8:00 a 16:00 sigue trabajando a las 16:00, y
            # pedirle que cierre la jornada le haría fichar una salida falsa. El
            # margen de salida no sirve para esto: es el mismo que decide desde
            # cuándo cuenta una hora extra. Quien se fue sin fichar llega a sus
            # horas igual ---la jornada abierta sigue sumando--- y recibe el aviso.
            # Con horario flexible no se espera al fin del turno: las horas se
            # cuentan desde que entró, y quien entró a las 7:00 recibe el aviso
            # a las 15:00.
            if (
                recon.status == "OPEN"
                and (flexible or local_now >= planned_end + exit_tol)
                and recon.worked_minutes >= recon.expected_minutes
                and (already := _times_due(person, day, PunchReminder.Kind.CLOCK_OUT, now))
                is not None
            ):
                due.append(DueReminder(person, day, PunchReminder.Kind.CLOCK_OUT, already))

    return due


def _days_off(company, people, now) -> dict:
    """Lo que hoy y ayer libra a cada uno de fichar la entrada, de una vez.

    `{persona: {día: None | [(desde, hasta), ...]}}`: `None` es el día entero
    (festivo de su centro, o ausencia aprobada de día entero); una lista, los
    tramos de permisos por horas aprobados.
    """
    from apps.absences.models import STOPS_THE_WHOLE_DAY, Absence, AbsenceStatus
    from apps.tenants.holidays import holidays_by_workplace, holidays_for
    from apps.users.workplace_history import workplaces_by_person

    people = list(people)
    if not people:
        return {}
    today = now.astimezone(company.tzinfo).date()
    # Un día de margen a cada lado: en Canarias o pasada la medianoche, el hoy de
    # la persona puede no ser el de la empresa.
    first, last = today - timedelta(days=2), today + timedelta(days=1)
    off: dict = {}

    by_workplace = holidays_by_workplace(first, last)
    by_person = workplaces_by_person(people, first, last)
    for person in people:
        for day in holidays_for(person, first, last, by_workplace, by_person):
            off.setdefault(person.pk, {})[day] = None

    approved = Absence.objects.filter(
        tenant=company,
        employee__in=people,
        status=AbsenceStatus.APPROVED,
        start_date__lte=last,
        end_date__gte=first,
    )
    for absence in approved.filter(STOPS_THE_WHOLE_DAY):
        day = max(absence.start_date, first)
        while day <= min(absence.end_date, last):
            off.setdefault(absence.employee_id, {})[day] = None
            day += timedelta(days=1)
    for absence in approved.filter(start_time__isnull=False, end_time__isnull=False):
        day = max(absence.start_date, first)
        while day <= min(absence.end_date, last):
            dias = off.setdefault(absence.employee_id, {})
            if day not in dias or dias[day] is not None:
                dias.setdefault(day, []).append((absence.start_time, absence.end_time))
            day += timedelta(days=1)
    return off


def _off_now(off, person, day, local_now) -> bool:
    """Si ahora mismo no se le espera: día libre, o dentro de un permiso por horas."""
    if day not in off.get(person.pk, {}):
        return False
    ranges = off[person.pk][day]
    if ranges is None:
        return True
    return any(low <= local_now.time() < high for low, high in ranges)


def missed_shift_notices_due(company, now=None) -> list[DueReminder]:
    """A quién avisar ahora de que ayer tenía turno y no fichó nada.

    - Los mismos turnos que lista la cola «Sin fichar»: terminados, sin un solo
      fichaje, sin ausencia ni festivo ni nada en trámite, y después de que la
      empresa lo activara. Si alguien ya lo resolvió o lo está resolviendo, no
      sale ahí y no se avisa.
    - Al día siguiente, en la hora de la persona: nunca el mismo día del turno.
    - Con sus preferencias: quien apagó los recordatorios no lo recibe, y en la
      ventana de descanso no se manda nada. Se manda al acabar la ventana.
    - Una sola vez por turno: si ya hay `PunchReminder` de ese tipo, no se repite.
    """
    from apps.punches.missed import pending_missed_shifts
    from apps.tenants.rules import WorkingTimeRules
    from apps.users.models import User

    now = now or timezone.now()
    rules = WorkingTimeRules.for_company(company)
    people = User.objects.workforce().filter(
        tenant=company, is_active=True, wants_punch_reminders=True
    )
    first = now.astimezone(company.tzinfo).date() - timedelta(days=MISSED_NOTICE_DAYS)
    rows = pending_missed_shifts(company=company, scope=people, first=first, now=now)
    if not rows:
        return []

    already = set(
        PunchReminder.objects.filter(
            tenant=company, kind=PunchReminder.Kind.MISSED, day__gte=first
        ).values_list("employee_id", "day")
    )
    by_id = {
        str(person.id): person for person in people.filter(id__in={r["employee"] for r in rows})
    }

    due = []
    for row in rows:
        person = by_id.get(row["employee"])
        if person is None:
            continue
        day = date.fromisoformat(row["day"])
        local_now = now.astimezone(person.tzinfo)
        if local_now.date() <= day or _asleep(local_now.time(), rules):
            continue
        if (person.id, day) in already:
            continue
        due.append(DueReminder(person, day, PunchReminder.Kind.MISSED, 0, row))
    return due


def _asleep(when, rules) -> bool:
    """Si a esa hora no se molesta a nadie.

    La ventana normal cruza la medianoche (de 21:00 a 07:00), así que la
    comparación va al revés que en un rango de un mismo día. Una ventana que no
    la cruce ---de 14:00 a 16:00, por ejemplo--- también funciona.
    """
    desde, hasta = rules.quiet_from, rules.quiet_until
    if desde == hasta:
        return False  # sin ventana: se avisa a cualquier hora
    if desde < hasta:
        return desde <= when < hasta
    return when >= desde or when < hasta


def _times_due(person, day, kind, now) -> int | None:
    """Cuántas veces se ha mandado ya, si toca mandarlo ahora; si no, None."""
    sent = PunchReminder.objects.filter(employee=person, day=day, kind=kind).first()
    if sent is None:
        return 0
    if sent.times >= TIMES:
        return None
    if (sent.last_sent_at or sent.sent_at) > now - REPEAT_EVERY:
        return None
    return sent.times


def send_reminders(company, now=None) -> int:
    """Send every due reminder, and record that it went out.

    The record is written whether or not the mail leaves: an SMTP hiccup must
    not turn into the same nudge every five minutes. A reminder is a courtesy,
    not part of the register --- losing one is a worse day for somebody, not a
    hole in the record.

    Two runs can overlap (a slow tick and the next one). The first send is
    guarded by the unique row, and a repeat by updating the count only if it is
    still the one this run read: whichever run loses sends nothing.
    """
    now = now or timezone.now()
    sent = 0
    for item in [*reminders_due(company, now), *missed_shift_notices_due(company, now)]:
        if item.already == 0:
            _, created = PunchReminder.objects.get_or_create(
                tenant=company,
                employee=item.employee,
                day=item.day,
                kind=item.kind,
                defaults={"last_sent_at": now},
            )
            if not created:
                continue
        else:
            won = PunchReminder.objects.filter(
                employee=item.employee, day=item.day, kind=item.kind, times=item.already
            ).update(times=F("times") + 1, last_sent_at=now)
            if not won:
                continue
        _deliver(item)
        sent += 1
    return sent


def _deliver(item) -> None:
    """Both channels, same message: the inbox and, if registered, the browser.

    Neither is the record and neither can fail into one. Push goes first because
    it is the one that arrives while somebody is still at work --- which is the
    only moment a "remember to clock out" is any use --- and the mail goes
    anyway, because a browser that was never registered would otherwise be
    silence. The mail goes only the first time: repeats are for the phone.
    """
    import logging

    from django.template.loader import render_to_string
    from django.utils import translation
    from django.utils.translation import gettext as _

    from apps.common.mail import send_without_failing
    from apps.notifications.push import send_push

    log = logging.getLogger(__name__)
    person = item.employee

    # This runs from a scheduled job, so no language is active. The person reads
    # their own, falling back to the company's, so a reminder does not arrive in
    # English to a Spanish worker just because it was cron that sent it. Subject
    # and body are both translated, so both go inside the override.
    language = person.locale or person.tenant.language
    if item.kind == PunchReminder.Kind.MISSED:
        _deliver_missed(item, language)
        return
    clock_in = item.kind == PunchReminder.Kind.CLOCK_IN
    try:
        with translation.override(language):
            body = render_to_string(
                "emails/punch_reminder.txt",
                {
                    "first_name": person.first_name,
                    "company": person.tenant.name,
                    "clock_in": clock_in,
                    "day": item.day.strftime("%d/%m/%Y"),
                },
            )
            subject = _("Remember to clock in") if clock_in else _("You have not clocked out yet")
            # Short on purpose: this lands on a lock screen. The long version is
            # in the mail, and the real answer is one tap away in the app.
            push_body = (
                _("Your shift has started and you have not clocked in.")
                if clock_in
                else _(
                    "Your day is still open. Clock out when you finish, "
                    "or ask for a correction if you already left."
                )
            )

        send_push(
            person,
            title=subject,
            body=push_body,
            url="/fichar",
            # One notification per person, day and kind: the same tag replaces
            # the previous one instead of stacking three identical cards.
            tag=f"punch-{item.kind}-{item.day.isoformat()}",
            # En el móvil, por el canal que suena y cae sobre la pantalla.
            urgent=True,
        )

        if person.email and item.already == 0:
            send_without_failing(
                subject=subject, message=body, to=person.email, what="a punch reminder"
            )
    except Exception:
        log.exception("Could not send punch reminder to %s", person.pk)


def _deliver_missed(item, language) -> None:
    """El aviso del día siguiente: tu turno no tiene fichajes, y qué hacer.

    Sin urgencia ---no hay nada que hacer en el minuto--- y como aviso personal,
    porque dice qué día tenía turno. Correo y móvil, una vez.
    """
    import logging

    from django.template.loader import render_to_string
    from django.utils import translation
    from django.utils.translation import gettext as _

    from apps.common.mail import send_without_failing
    from apps.notifications.push import send_push

    log = logging.getLogger(__name__)
    person = item.employee
    day = item.day.strftime("%d/%m/%Y")
    hours = ", ".join(f"{s['start']}-{s['end']}" for s in (item.shift or {}).get("segments", []))
    try:
        with translation.override(language or None):
            subject = _("Your shift of %(day)s has no clock events") % {"day": day}
            push_body = _(
                "If you worked, ask for a correction with the real times. If you did not, "
                "ask for the absence."
            )
            body = render_to_string(
                "emails/missed_shift_notice.txt",
                {
                    "first_name": person.first_name,
                    "company": person.tenant.name,
                    "day": day,
                    "hours": hours,
                },
            )
        send_push(
            person,
            title=subject,
            body=push_body,
            url="/mi-jornada",
            tag=f"punch-{item.kind}-{item.day.isoformat()}",
            personal=True,
        )
        if person.email:
            send_without_failing(
                subject=subject, message=body, to=person.email, what="a missed shift notice"
            )
    except Exception:
        log.exception("Could not send the missed shift notice to %s", person.pk)
