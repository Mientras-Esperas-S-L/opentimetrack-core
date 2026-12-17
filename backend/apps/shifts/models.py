"""Shifts: when somebody is expected to work.

ADR-0012 §2 draws the line this module lives on, and it is the easiest one to
get wrong: **a shift says when work can happen; planning says what gets done in
that time.** The Core owns the first. An application that assigns routes reads
availability from here before planning; it does not set it.

Two things a shift is emphatically not:

- **It is not the record.** What somebody was expected to work and what they
  actually worked are different facts, and the second one is the evidence. A
  roster that quietly became the record would be the exact fraud art. 34.9 ET
  exists to prevent. Nothing here ever writes a `Punch`.
- **It is not a decision about compliance.** Rosters that depart from the rest
  rules are reported, never refused --- see `apps.tenants.rules`.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from django.core.exceptions import ValidationError
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.common.models import TenantOwnedModel


def validate_segments(value) -> None:
    """Segments are `[{"start": "08:00", "end": "16:00"}, ...]`.

    Validated here rather than trusted, because a malformed segment does not
    fail until something tries to compare a roster against a real day --- by
    which time the shift has been on a screen for a week.
    """
    if not isinstance(value, list) or not value:
        raise ValidationError(_("A shift needs at least one time span."))

    for span in value:
        if not isinstance(span, dict) or "start" not in span or "end" not in span:
            raise ValidationError(_("Each span needs a start and an end."))
        try:
            time.fromisoformat(span["start"])
            time.fromisoformat(span["end"])
        except (ValueError, TypeError) as exc:
            raise ValidationError(_("Times are written as HH:MM.")) from exc


def span_minutes(span: dict) -> int:
    """Length of one span, in minutes.

    An end earlier than the start means the span runs past midnight --- a night
    shift from 22:00 to 06:00 --- not an error. Treating it as one would make the
    product unusable for exactly the sector with the strictest rules.
    """
    start = time.fromisoformat(span["start"])
    end = time.fromisoformat(span["end"])

    minutes = (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
    return minutes if minutes > 0 else minutes + 24 * 60


class ShiftPattern(TenantOwnedModel):
    """A reusable shape of a working day: mornings, nights, a split day.

    Kept apart from the assignment so that changing what "morning" means does
    not require touching every day it was ever used on --- and, more to the
    point, so that changing it does **not** silently rewrite the past. An
    assignment copies the spans it was created with.
    """

    name = models.CharField(_("name"), max_length=80)
    segments = models.JSONField(
        _("time spans"),
        validators=[validate_segments],
        help_text=_("Pairs of start and end times. Two of them make a split day."),
    )
    colour = models.CharField(
        _("colour"),
        max_length=7,
        default="#1b5e4a",
        help_text=_("Hex, for the roster. Never the only way a shift is identified."),
    )
    is_active = models.BooleanField(_("active"), default=True)
    # Horario flexible: la hora de entrada es una referencia, no una cita. Solo
    # cambia los avisos y las etiquetas del día ---las horas debidas, las extra
    # y lo que se ficha son lo mismo---, así que se lee del turno tal como está
    # hoy y vale también para los días ya puestos. Con las horas no se hace así,
    # porque reescribir las de un día publicado sí cambiaría el saldo.
    flexible = models.BooleanField(
        _("flexible hours"),
        default=False,
        help_text=_(
            "The start time is a reference: reminded at that time if nobody has "
            "clocked in, never counted as late, and reminded to clock out once "
            "the day's hours are worked."
        ),
    )

    class Meta:
        verbose_name = _("shift pattern")
        verbose_name_plural = _("shift patterns")
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "name"], name="shift_pattern_name_unique_per_company"
            )
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def minutes(self) -> int:
        return sum(span_minutes(span) for span in self.segments)


class Shift(TenantOwnedModel):
    """One person, one day, the hours they are expected to work."""

    employee = models.ForeignKey(
        "users.User",
        on_delete=models.CASCADE,
        related_name="shifts",
        verbose_name=_("employee"),
    )
    day = models.DateField(_("day"))

    # Where it came from, for the roster. The spans below are the truth: a
    # pattern edited afterwards must not change a day already published.
    pattern = models.ForeignKey(
        ShiftPattern,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="shifts",
        verbose_name=_("pattern"),
    )
    segments = models.JSONField(_("time spans"), validators=[validate_segments])
    note = models.CharField(_("note"), max_length=200, blank=True)

    class Meta:
        verbose_name = _("shift")
        verbose_name_plural = _("shifts")
        ordering = ["day"]
        indexes = [
            models.Index(fields=["tenant", "day"]),
            models.Index(fields=["employee", "day"]),
        ]
        constraints = [
            # One shift per person per day. A split day is several spans inside
            # one shift, not two shifts --- otherwise "what is expected today"
            # has no single answer, and every comparison against the record
            # would have to guess which one it meant.
            models.UniqueConstraint(fields=["employee", "day"], name="one_shift_per_person_per_day")
        ]

    def __str__(self) -> str:
        return f"{self.employee_id} {self.day}"

    def clean(self):
        validate_segments(self.segments)

    @property
    def minutes(self) -> int:
        return sum(span_minutes(span) for span in self.segments)

    @property
    def is_flexible(self) -> bool:
        """Si su turno tiene horario flexible. Un día sin turno de origen, no."""
        return bool(self.pattern_id) and self.pattern.flexible

    @property
    def starts_at(self) -> datetime:
        """First span's start, as a naive local datetime."""
        first = min(self.segments, key=lambda s: s["start"])
        return datetime.combine(self.day, time.fromisoformat(first["start"]))

    @property
    def ends_at(self) -> datetime:
        """Last span's end, rolling into the next day when it wraps midnight."""
        last = max(self.segments, key=lambda s: s["start"])
        end = time.fromisoformat(last["end"])
        start = time.fromisoformat(last["start"])
        finish = datetime.combine(self.day, end)
        return finish + timedelta(days=1) if end <= start else finish

    def night_minutes(self, night_from: time, night_to: time) -> int:
        """How much of the day falls inside the night window.

        The figure `overlaps_night` deliberately does not give. Art. 36.1 counts
        hours, not shifts: somebody finishing at 22:30 touches the window every
        day and is not a night worker, and a check built on "touches" would put
        the whole of hospitality under limits that do not apply to them.
        """
        return sum(_overlap(span, night_from, night_to) for span in self.segments)

    def overlaps_night(self, night_from: time, night_to: time) -> bool:
        """Whether any span touches the night window.

        Only a hint for the roster. Art. 36.1 ET attaches its limits to somebody
        who **holds the status of night worker** --- three hours daily or a third
        of the annual working day --- not to anybody who happens to work between
        22:00 and 06:00. Getting that backwards was one of the four errors the
        legal review corrected, and it is not going to be reintroduced here.
        """
        for span in self.segments:
            start = time.fromisoformat(span["start"])
            end = time.fromisoformat(span["end"])
            if _touches(start, end, night_from, night_to):
                return True
        return False


def _unroll(a: time, b: time) -> list[tuple[int, int]]:
    """A clock range as minute ranges, splitting one that wraps midnight.

    Written out rather than comparing the times directly because **either**
    range can wrap: a shift can (22:00-06:00) and so can the night window, which
    is the usual case but not the only one --- a company can configure
    02:00-04:00, and the first version of this said yes to every morning shift
    because it assumed the wrap.
    """
    first_minute = a.hour * 60 + a.minute
    last_minute = b.hour * 60 + b.minute
    if last_minute > first_minute:
        return [(first_minute, last_minute)]
    return [(first_minute, 1440), (0, last_minute)]


def _touches(start: time, end: time, night_from: time, night_to: time) -> bool:
    """Whether a span overlaps the night window at all."""
    for span_from, span_to in _unroll(start, end):
        for night_start, night_end in _unroll(night_from, night_to):
            if span_from < night_end and night_start < span_to:
                return True
    return False


def _overlap(span: dict, night_from: time, night_to: time) -> int:
    """Minutes of one span that fall inside the night window.

    Every piece of the span is measured against every piece of the window, so a
    shift wrapping midnight against a window that also wraps --- the ordinary
    22:00-06:00 night --- adds up correctly instead of counting one side twice.
    """
    start = time.fromisoformat(span["start"])
    end = time.fromisoformat(span["end"])
    total = 0
    for span_from, span_to in _unroll(start, end):
        for night_start, night_end in _unroll(night_from, night_to):
            total += max(0, min(span_to, night_end) - max(span_from, night_start))
    return total


def working_days_between(first: date, last: date):
    """Every day in the range, ends included."""
    current = first
    while current <= last:
        yield current
        current += timedelta(days=1)


class ShiftNotice(TenantOwnedModel):
    """Que a alguien le cambiaron el turno, y la prueba de que lo supo.

    El RD 723/2026 pide a la empresa avisar de los cambios de jornada y de turno
    con un preaviso mínimo (art. 3.2.g) y, si lo hace por un canal electrónico,
    poder probar que el aviso se transmitió y se recibió (art. 6). Hasta ahora
    el cuadrante se cambiaba y la persona se enteraba ---o no--- mirando la
    pantalla: no quedaba ni el aviso ni cuándo llegó.

    Un aviso por persona y por operación, con lo que cambió día a día. Las horas
    las pone el servidor y **no se pueden reescribir**: cada una se rellena una
    vez y la base de datos rechaza cualquier otro cambio, y también borrar
    (migración `0004`). Sin eso no prueba nada: quien tendría interés en
    retocarla es justo quien la presenta.

    - `created_at`: cuándo se envió.
    - `emailed_at` y `pushed_at`: cuándo lo aceptó cada canal. Que lo aceptara
      no es que llegara.
    - `delivered_at`: cuándo llegó a una aplicación de la persona, la nuestra o
      la de otro producto con su sesión. `delivered_via` dice cuál.
    - `read_at`: cuándo la persona dijo que lo había visto.
    """

    employee = models.ForeignKey(
        "users.User",
        # Un aviso es parte del rastro de esa persona: quien lo tiene no se
        # borra, se da de baja. Ver `apps.users.erase`.
        on_delete=models.PROTECT,
        related_name="shift_notices",
        verbose_name=_("employee"),
    )
    changed_by = models.ForeignKey(
        "users.User",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="shift_notices_sent",
        verbose_name=_("changed by"),
    )
    #: `[{"day": "2026-10-27", "before": [spans] | null, "after": [spans] | null}]`.
    #: `null` es «sin turno»: antes nulo es un turno nuevo, después nulo es uno
    #: anulado.
    changes = models.JSONField(_("changes"))
    first_day = models.DateField(_("first day affected"))
    #: Días entre el aviso y el primer día que cambia, y si quedó por debajo del
    #: preaviso que la empresa tenía puesto **en ese momento**. Se guardan porque
    #: el ajuste puede cambiar después, y la pregunta es si se cumplió entonces.
    notice_days = models.IntegerField(_("days of notice"))
    short_notice = models.BooleanField(_("under the company's minimum notice"), default=False)

    emailed_at = models.DateTimeField(_("emailed at"), null=True, blank=True)
    pushed_at = models.DateTimeField(_("pushed at"), null=True, blank=True)
    delivered_at = models.DateTimeField(_("delivered at"), null=True, blank=True)
    delivered_via = models.CharField(_("delivered through"), max_length=120, blank=True)
    read_at = models.DateTimeField(_("read at"), null=True, blank=True)
    read_via = models.CharField(_("read through"), max_length=120, blank=True)

    class Meta:
        verbose_name = _("shift change notice")
        verbose_name_plural = _("shift change notices")
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["employee", "read_at"])]

    def __str__(self) -> str:
        return f"{self.employee_id} {self.first_day}"


class PendingShiftChange(TenantOwnedModel):
    """Un día de alguien que ha cambiado y del que aún no se ha avisado.

    El cuadrante se corrige a trazos: se pinta, se deshace, se vuelve a pintar.
    Avisar de cada trazo mandaba a la persona un aviso por cada uno ---y dos
    seguidos, que se anulan, por pintar y deshacer---. Así que lo que cambia se
    apunta aquí, con lo que había **antes del primer cambio**, y el aviso sale
    cuando lleva unos minutos quieto, con lo que de verdad cambió. Si se quedó
    como estaba, no sale nada. Ver `apps.shifts.notices.publicar`.

    No es prueba de nada: es una cola. La prueba es el `ShiftNotice`.
    """

    employee = models.ForeignKey(
        "users.User",
        on_delete=models.CASCADE,
        related_name="pending_shift_changes",
        verbose_name=_("employee"),
    )
    day = models.DateField(_("day"))
    original = models.JSONField(_("what it was"), null=True, blank=True)
    changed_by = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("changed by"),
    )

    class Meta:
        verbose_name = _("pending shift change")
        verbose_name_plural = _("pending shift changes")
        constraints = [
            models.UniqueConstraint(
                fields=["employee", "day"], name="one_pending_change_per_person_and_day"
            )
        ]

    def __str__(self) -> str:
        return f"{self.employee_id} {self.day}"
