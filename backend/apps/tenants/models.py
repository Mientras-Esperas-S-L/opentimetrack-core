"""The company: unit of isolation for the whole system."""

from __future__ import annotations

import zoneinfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.common.models import BaseModel


def validate_time_zone(value: str) -> None:
    """Accept any IANA zone, not a closed list.

    Spain alone spans two zones (Europe/Madrid and Atlantic/Canary), so a fixed
    list would be wrong even for the first market.
    """
    if value not in zoneinfo.available_timezones():
        raise ValidationError(
            _("%(value)s is not a valid IANA time zone."),
            params={"value": value},
        )


#: Lo que se escribe entre los caracteres de un identificador fiscal y no forma
#: parte de él: «B-12345678», «B 12345678» y «B.12.345.678» son «B12345678».
_SEPARADORES_DEL_CIF = ("-", " ", ".")


def normalise_tax_id(value: str) -> str:
    """El identificador fiscal sin separadores y en mayúsculas, para comparar."""
    limpio = (value or "").strip()
    for separador in _SEPARADORES_DEL_CIF:
        limpio = limpio.replace(separador, "")
    return limpio.upper()


def companies_with_tax_id(value: str):
    """Las empresas cuyo identificador fiscal es ese, escrito como se escriba.

    Se compara sin separadores **en los dos lados**: el guardado puede llevarlos
    ---se guarda como se dio de alta--- y el que se teclea en la pantalla de
    entrada también. Comparando tal cual, «B-12345678» no encontraba a la empresa
    dada de alta como «B12345678», y la respuesta era «credenciales incorrectas».
    """
    from django.db.models import F, Value
    from django.db.models.functions import Replace, Upper

    limpio = F("tax_id")
    for separador in _SEPARADORES_DEL_CIF:
        limpio = Replace(limpio, Value(separador), Value(""))
    return Tenant.objects.annotate(_cif_normalizado=Upper(limpio)).filter(
        _cif_normalizado=normalise_tax_id(value)
    )


def default_time_zone() -> str:
    return settings.DEFAULT_TENANT_TIME_ZONE


class Tenant(BaseModel):
    """A company. No data query may cross this boundary."""

    name = models.CharField(_("legal name"), max_length=255)

    # Deliberately free-form: it holds a Spanish CIF/NIF today, but also a VAT
    # number, an EIN or whatever the jurisdiction uses. Country-specific checks
    # belong in the serializer, where the error can be explained.
    tax_id = models.CharField(
        _("tax identifier"),
        max_length=32,
        unique=True,
        help_text=_("Company tax number (CIF/NIF, VAT, EIN…)."),
    )
    country = models.CharField(
        _("country"),
        max_length=2,
        default="ES",
        help_text=_("ISO 3166-1 alpha-2 code. Selects the applicable legal rules."),
    )
    time_zone = models.CharField(
        _("time zone"),
        max_length=64,
        default=default_time_zone,
        validators=[validate_time_zone],
        help_text=_("IANA name. Storage is always UTC; this only affects display."),
    )
    language = models.CharField(
        _("language"),
        max_length=10,
        default=settings.LANGUAGE_CODE,
        choices=settings.LANGUAGES,
        help_text=_(
            "Language the company works in. A person can override it for "
            "themselves; the browser's setting is only used when neither is set."
        ),
    )

    # Holiday entitlement comes from the collective agreement, so both of these
    # are parameters the company sets, not truths the system knows.
    annual_leave_days = models.PositiveSmallIntegerField(
        _("annual leave days"),
        default=22,
        help_text=_(
            "Days of holiday per reference period, in the unit chosen below. Art. "
            "38 ET sets a floor of 30 calendar days, which is 22 working days on a "
            "five-day week; the agreement may give more. An individual employee can "
            "be given a different figure."
        ),
    )
    # Two figures that look the same and are not: thirty is the legal minimum in
    # calendar days and twenty-two is the same minimum in working days. Which
    # one the number above means used to be settled only by a `help_text`, while
    # the balance counted the other --- so a fortnight off took fourteen days
    # from an allowance of twenty-two, and everybody ran out around October.
    leave_days_are_working_days = models.BooleanField(
        _("counted in working days"),
        default=True,
        help_text=_(
            "On: only the days the person was due to work are deducted, so a "
            "fortnight off costs ten. Off: every day between the two dates is "
            "deducted, weekends included, and the figure above should be the "
            "calendar-day one from the agreement."
        ),
    )
    leave_year_start_month = models.PositiveSmallIntegerField(
        _("reference period starts in"),
        default=1,
        choices=[(m, m) for m in range(1, 13)],
        help_text=_(
            "Month the holiday reference period begins. 1 = calendar year. The "
            "period is not necessarily the calendar year: the agreement decides."
        ),
    )

    # A manager used to see the whole company, everywhere, with departments as
    # nothing but a filter. In a product where an absence can say somebody is
    # ill, that is not a small default to have got wrong.
    managers_see_whole_company = models.BooleanField(
        _("managers see the whole company"),
        default=False,
        help_text=_(
            "Off: a manager reads and resolves only for the departments they were "
            "put in charge of. On: for everybody, which is what a company small "
            "enough not to have departments wants."
        ),
    )

    # Where somebody clocks in, for people who start the day on the street, not at an
    # office. Off by default: a location is sensitive and only worth taking
    # when the company has a reason for it. It travels in the punch's `evidence`, outside
    # the integrity hash, and is purged with the rest of the security metadata.
    punch_location = models.BooleanField(
        _("keep the location of each punch"),
        default=False,
        help_text=_(
            "On: when somebody clocks in from the web or the phone, the place is kept with "
            "the punch, if the device gives it. Off: nothing is asked and nothing is kept. "
            "The person is told on the clock-in screen. A punch is never refused for lack "
            "of a location."
        ),
    )

    # Desde cuándo se buscan turnos sin fichar. Lo fija la migración que trajo la
    # función ---el momento del despliegue--- y, en una empresa nueva, su alta.
    # Nunca hacia atrás: activarlo no puede llenar la cola de golpe con todo lo
    # que pasó antes, cuando nadie lo estaba mirando. Un turno cuenta solo si
    # termina después de este instante.
    missed_shifts_since = models.DateTimeField(
        _("missed shifts are looked for since"),
        default=timezone.now,
        help_text=_(
            "Shifts that ended before this moment are never listed as missed. Set "
            "when the feature arrived, or when the company was created."
        ),
    )

    # ------------------------------------------------- where punching comes from

    class PunchEntry(models.TextChoices):
        """Which door people are expected to clock in through."""

        ANY = "ANY", _("The interface and any integrated application")
        APPLICATION = "APPLICATION", _("Preferably the integrated application")
        TERMINAL_ONLY = "TERMINAL_ONLY", _("Shared terminals only")

    punch_entry = models.CharField(
        _("how people clock in"),
        max_length=16,
        default=PunchEntry.ANY,
        choices=PunchEntry.choices,
        help_text=_(
            "When a managing application is the one that knows the context of each punch "
            "(which site, which job), a punch made here arrives without it. Setting this to "
            "the application moves the button in this interface out of the way -- it does "
            "**not** remove it: if the application is unavailable, somebody would be working "
            "with no way to record their day, and the system that answers to an inspection "
            "is this one."
        ),
    )

    offline_punch_grace_hours = models.PositiveSmallIntegerField(
        _("how late an offline punch may arrive"),
        default=24,
        help_text=_(
            "Somebody clocking in out in the field with no signal stays queued on their "
            "device and arrives late. Within this many hours the punch is accepted with the "
            "time the device declares, and both times are kept. Past it, it goes through the "
            "correction flow instead, where somebody approves it and that is on the record. "
            "Zero means every punch counts from when it reached the server."
        ),
    )

    payroll_period = models.CharField(
        _("pay period"),
        max_length=16,
        default="MONTHLY",
        choices=[
            ("MONTHLY", _("Monthly")),
            ("FORTNIGHTLY", _("Every two weeks")),
            ("WEEKLY", _("Weekly")),
        ],
        help_text=_(
            "Art. 6.1: a copy of the summary for this period goes out with the "
            "payslip. Not necessarily a calendar month --- art. 29.1 ET only caps "
            "the interval at one."
        ),
    )

    # Este valor **sí borra**, desde el 27/08/2026: lo aplica
    # `purge_expired_records`, que corre a diario junto a su hermano
    # `purge_security_metadata`. Estuvo declarando una política que nadie
    # cumplía desde la vuelta 60 de la auditoría hasta esa fecha.
    #
    # El suelo del art. 34.9 se vuelve a aplicar ahí, sobre el valor leído de
    # esta fila: la validación de la API no alcanza a un número escrito por
    # shell o por importación, y el que borra es el comando.
    record_retention_years = models.PositiveSmallIntegerField(
        _("record retention (years)"),
        default=4,
        help_text=_(
            "How long clock events are kept, after which they are deleted. Four "
            "years is the floor set by art. 34.9 ET; a longer period needs its "
            "own justification, since keeping data because it might be useful is "
            "not a basis. Leave and contracts are not affected: they are not the "
            "working time record and they do not live off this period."
        ),
    )
    security_metadata_retention_days = models.PositiveSmallIntegerField(
        _("security metadata retention (days)"),
        default=365,
        help_text=_(
            "How long the IP address, device and user agent of each event are "
            "kept. They serve to spot anomalies, not to prove working time: "
            "purging them leaves the record intact."
        ),
    )

    settings = models.JSONField(_("settings"), default=dict, blank=True)
    is_active = models.BooleanField(_("active"), default=True)

    class Meta:
        verbose_name = _("company")
        verbose_name_plural = _("companies")
        ordering = ["name"]

    def __str__(self) -> str:
        return f"{self.name} ({self.tax_id})"

    @property
    def tzinfo(self) -> zoneinfo.ZoneInfo:
        return zoneinfo.ZoneInfo(self.time_zone)


class TenantLimits(BaseModel):
    """Usage limits for a company.

    The Core knows nothing about plans or prices: it only enforces the limits it
    has configured. Unset means unlimited, which is what a self-hosted install
    gets by default.

    A managed service writes here through the API when a subscription changes.
    Keeping the limit as local data is what allows enforcing it synchronously
    without asking anyone over the network.
    """

    tenant = models.OneToOneField(
        Tenant,
        on_delete=models.CASCADE,
        related_name="limits",
        verbose_name=_("company"),
    )
    # Aquí vivían `max_employees`, `max_admins` y `max_storage_mb`. Se han
    # quitado: un tope de plantilla y una cuota de disco son límites de
    # facturación, y facturar es cosa del servicio alojado, no de Core.
    #
    # No eran código muerto del todo, y eso era lo malo. `max_employees` se
    # comprobaba de verdad al dar de alta a alguien, así que una instalación
    # propia con una fila de límites podía negarse a añadir empleados con un
    # «The employee limit for this company is reached.» que no venía de ningún
    # contrato: se lo ponía el software a sí mismo. En un producto que se
    # ofrece abierto e integrable eso es justo lo que no puede pasar.
    #
    # `features` se queda porque no es una cuota: dice qué hay montado, no
    # cuánto se ha pagado.
    features = models.JSONField(_("enabled features"), default=dict, blank=True)

    class Meta:
        verbose_name = _("company limits")
        verbose_name_plural = _("company limits")

    def __str__(self) -> str:
        return f"Limits for {self.tenant.name}"


# Applications live in their own module for readability, but Django needs them
# imported here to discover the models.
from apps.tenants.applications import (  # noqa: E402
    Application,
    ApplicationCredential,
    ApplicationScope,
)
from apps.tenants.rules import WorkingTimeRules  # noqa: E402

__all__ = [
    "Application",
    "ApplicationCredential",
    "ApplicationScope",
    "Tenant",
    "TenantLimits",
    "WorkingTimeRules",
]


# Imported here so Django discovers the model: `holidays.py` is a separate
# module because public holidays are their own subject, not because they are a
# separate app.
from apps.tenants.holidays import HolidayScope, PublicHoliday  # noqa: E402,F401
