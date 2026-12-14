"""The audit trail. Append-only, and enforced by the database.

ADR-0003 asked for this and it was never built, which is the worst combination:
the security documentation described a guarantee the code did not provide.

What it is for. `PunchCorrection` already records who changed a clock event and
why, so that part was covered. What nobody could answer was the other half:
**who read somebody else's record**, who changed a role, who exported an
inspection report, who revoked an application's credential. A system that
proves working time but cannot say who has been looking at it is only half a
record.

Three decisions worth stating.

**Append-only means the database refuses.** Overriding `save()` and `delete()`
stops honest mistakes; it does nothing against a bug, a shell, or an
administrator with a psql prompt. A rule that only holds while the application
behaves is not a rule. The migration installs a trigger that raises on UPDATE
and DELETE, so the guarantee survives the code.

**Not everything gets logged.** A row per request would be unreadable within a
week, and an audit trail nobody reads is theatre. What goes in is reading
*another person's* data and changing anything that affects the record or who
can reach it. Reading your own leaves no trace: you are entitled to it, and
logging it would only bury the entries that matter.

**No timestamps but one.** `BaseModel` brings `updated_at`, which in a table
that cannot be updated is a contradiction that invites somebody to trust it.
This model does not inherit it.
"""

from __future__ import annotations

import uuid

from django.db import models
from django.utils.translation import gettext_lazy as _


class AuditAction(models.TextChoices):
    """What happened. Kept as a closed list so the trail can be searched.

    Free text would make every query a `LIKE` and every rename a silent gap in
    the history.
    """

    # Somebody looked at data that was not their own.
    RECORD_VIEWED = "RECORD_VIEWED", _("Read somebody else's record")
    REPORT_EXPORTED = "REPORT_EXPORTED", _("Exported a working time report")
    DOCUMENT_DOWNLOADED = "DOCUMENT_DOWNLOADED", _("Downloaded a supporting document")

    # Somebody changed the record.
    CORRECTION_REQUESTED = "CORRECTION_REQUESTED", _("Requested a correction")
    CORRECTION_APPROVED = "CORRECTION_APPROVED", _("Approved a correction")
    CORRECTION_REJECTED = "CORRECTION_REJECTED", _("Rejected a correction")
    PUNCH_VOIDED = "PUNCH_VOIDED", _("Voided a clock event")
    CORRECTION_DISPUTED = "CORRECTION_DISPUTED", _("Disagreed with a proposed change")
    CORRECTION_IMPOSED = "CORRECTION_IMPOSED", _("Applied a change without agreement")
    CORRECTION_WITHDRAWN = "CORRECTION_WITHDRAWN", _("Withdrew a proposed change")

    # Somebody decided about time off.
    # Pedir no estaba: lo que se anotaba era resolver. Con una aplicación pidiendo en
    # nombre de alguien, quién lo pidió deja de ser evidente y hay que guardarlo.
    ABSENCE_REQUESTED = "ABSENCE_REQUESTED", _("Requested leave")
    ABSENCE_APPROVED = "ABSENCE_APPROVED", _("Approved leave")
    ABSENCE_REJECTED = "ABSENCE_REJECTED", _("Rejected leave")
    ABSENCE_CANCELLED = "ABSENCE_CANCELLED", _("Cancelled a leave request")
    OVERTIME_AUTHORISED = "OVERTIME_AUTHORISED", _("Authorised overtime")
    OVERTIME_REJECTED = "OVERTIME_REJECTED", _("Did not authorise overtime")
    MISSED_SHIFT_UNJUSTIFIED = (
        "MISSED_SHIFT_UNJUSTIFIED",
        _("Recorded a missed shift as unjustified"),
    )
    MISSED_SHIFT_REOPENED = "MISSED_SHIFT_REOPENED", _("Undid an unjustified missed shift")
    HOLIDAY_RECOVERY_CONFIRMED = (
        "HOLIDAY_RECOVERY_CONFIRMED",
        _("Confirmed holiday recovered from sick leave"),
    )
    HOLIDAY_RECOVERY_DISMISSED = (
        "HOLIDAY_RECOVERY_DISMISSED",
        _("Dismissed a holiday recovery"),
    )

    # Somebody changed who can do what.
    PERSON_CREATED = "PERSON_CREATED", _("Added a person")
    PERSON_UPDATED = "PERSON_UPDATED", _("Changed a person")
    PERSON_DEACTIVATED = "PERSON_DEACTIVATED", _("Deactivated a person")
    PERSON_REACTIVATED = "PERSON_REACTIVATED", _("Reactivated a person")
    ROLE_CHANGED = "ROLE_CHANGED", _("Changed a role")
    # El cuadrante no dejaba rastro de nada, y esta es la operación que más
    # falta hace que lo deje: cambia quién trabaja qué día, y a veces se hace
    # sabiendo que a quien lo coge se le quedan menos de doce horas de descanso.
    # Quien lo decidió y cuándo es lo que después nadie recuerda.
    SHIFT_REASSIGNED = "SHIFT_REASSIGNED", _("Moved a shift to somebody else")
    # El cuadrante en bloque. Una sola entrada por operación y no una por turno:
    # pintar un mes a veinte personas son seiscientas filas, y seiscientas
    # entradas idénticas no son un rastro, son ruido que entierra el resto.
    #
    # Lo que hay que poder responder después es quién repintó, cuándo, y sobre
    # qué tramo ---y en el caso de vaciar, cuántos turnos se llevó por delante---.
    SHIFTS_ASSIGNED = "SHIFTS_ASSIGNED", _("Painted shifts over a period")
    SHIFTS_CLEARED = "SHIFTS_CLEARED", _("Cleared shifts over a period")
    # Cuánto da un permiso es lo que se le debe a la plantilla. Bajar el de
    # matrimonio de quince días a diez cambia el derecho de todo el mundo, y no
    # constaba quién lo había hecho.
    LEAVE_TYPE_CHANGED = "LEAVE_TYPE_CHANGED", _("Changed what a leave grants")
    # El armazón contra el que se mide el registro: centros, departamentos,
    # turnos-tipo y el calendario de festivos. Ninguno dejaba rastro, y no son
    # decoración: un centro lleva su zona horaria ---cambiarla mueve el límite
    # del día de toda su gente--- y un festivo decide qué cuenta como laborable.
    #
    # Una sola acción para los cuatro, con `target_type` diciendo cuál. Cuatro
    # entradas del enum para el mismo hecho ---«alguien cambió el marco»--- solo
    # harían más difícil filtrar el rastro.
    STRUCTURE_CHANGED = "STRUCTURE_CHANGED", _("Changed the structure or the calendar")
    # Sending it hands somebody a way into the company's records, so it is a
    # change to who can do what and not a piece of housekeeping.
    INVITATION_SENT = "INVITATION_SENT", _("Sent a link to set a password")

    # Somebody changed the rules the record is measured against.
    SETTINGS_CHANGED = "SETTINGS_CHANGED", _("Changed company settings")
    RULES_CHANGED = "RULES_CHANGED", _("Changed working time rules")

    # Applications acting on the company's behalf.
    APPLICATION_CREATED = "APPLICATION_CREATED", _("Registered an application")
    APPLICATION_REVOKED = "APPLICATION_REVOKED", _("Revoked an application credential")
    APPLICATION_ACTED_AS = "APPLICATION_ACTED_AS", _("Obtained a session for a person")
    SESSIONS_ENDED = "SESSIONS_ENDED", _("Ended somebody's sessions")
    #: Por dónde entra la gente de una empresa: su proveedor de identidad y los
    #: dominios de correo que van a él. No es «estructura» ---no cambia cómo se
    #: mide la jornada--- es control de acceso: quien toque esto decide con qué
    #: sistema se demuestra ser alguien aquí, y eso tiene que constar con nombre.
    IDENTITY_CHANGED = "IDENTITY_CHANGED", _("Changed how people sign in")

    # Housekeeping that removes data.
    METADATA_PURGED = "METADATA_PURGED", _("Purged security metadata")
    #: El registro de una jornada que ha pasado su plazo de conservación. Es la
    #: única acción del producto que **borra registro**, y por eso su asiento es
    #: lo único que quedará de esos días: dice cuántos, hasta qué fecha y con qué
    #: plazo declarado. El asiento no se puede borrar ---la tabla es de solo
    #: añadir--- así que una empresa nunca puede quedarse sin poder demostrar
    #: por qué ya no tiene aquellos fichajes.
    RECORD_PURGED = "RECORD_PURGED", _("Purged expired working time records")
    #: Se entregó a alguien su propio registro por un enlace, sin cuenta. Dos
    #: asientos por entrega: uno cuando se genera el enlace ---con quién lo
    #: generó--- y otro cuando se descarga. Sin el segundo no se puede demostrar
    #: que la solicitud del art. 15 RGPD llegó a atenderse, solo que se contestó.
    RECORD_DELIVERED = "RECORD_DELIVERED", _("Delivered somebody their own record")
    #: Un alta equivocada, retirada. Solo se permite cuando esa persona no dejó
    #: nada que explicar ---ni trabajo suyo ni decisiones sobre el de otros--- así
    #: que este asiento **es lo único que queda de que existió**. Por eso lleva el
    #: nombre y el correo dentro, y no solo el identificador de una fila que ya no
    #: está.
    PERSON_ERASED = "PERSON_ERASED", _("Erased a person who left no record")
    #: Soporte de la instalación entró en la empresa. Lo que haga dentro sale
    #: además con su nombre en cada asiento; este dice cuándo y quién abrió.
    SUPPORT_ENTERED = "SUPPORT_ENTERED", _("Support entered the company")

    # Failed sign-ins are deliberately absent. ATOMIC_REQUESTS is on and DRF
    # rolls the transaction back when it returns an error, so an entry written
    # during a failing request never lands. They go to the application log
    # instead --- see SignInView._record_failed_attempt.


class AuditLog(models.Model):
    """One thing that happened, and who did it.

    Not a `TenantOwnedModel` on purpose: that base brings `updated_at` and a
    manager built for mutable data. The company is still here as a column and
    the queryset is still scoped --- see `AuditLogViewSet` --- but the
    inheritance would carry promises this table cannot keep.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    at = models.DateTimeField(_("when"), auto_now_add=True, db_index=True)

    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.PROTECT,
        related_name="audit_entries",
        verbose_name=_("company"),
    )

    # SET_NULL, not CASCADE: deleting a person must never erase what they did.
    actor = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_entries",
        verbose_name=_("who"),
    )
    # Their name as it was, copied. The foreign key can go null and a person can
    # be renamed; an entry that reads "somebody, at some point" is worthless.
    actor_label = models.CharField(_("who (as recorded)"), max_length=160, blank=True)

    action = models.CharField(_("action"), max_length=32, choices=AuditAction, db_index=True)

    # What it was about. Loose on purpose --- a UUID and a readable label ---
    # rather than a generic foreign key: the trail has to survive the target
    # being deleted, and a dangling reference is worse than a copied name.
    target_type = models.CharField(_("type"), max_length=32, blank=True)
    target_id = models.UUIDField(_("identifier"), null=True, blank=True, db_index=True)
    target_label = models.CharField(_("what (as recorded)"), max_length=200, blank=True)

    # {field: [before, after]}. Only fields that matter: ADR-0003 warns about
    # personal data ending up in here, and the trail is kept for four years.
    changes = models.JSONField(_("changes"), default=dict, blank=True)
    note = models.CharField(_("note"), max_length=300, blank=True)

    # Aquí vivía `ip_address`. Se ha quitado, y el motivo es que chocaba de
    # frente con la otra garantía de esta tabla.
    #
    # Una IP es dato personal ---está resuelto desde Breyer, y la AEPD lo trata
    # así---, y el RGPD pide poder borrarla cuando alguien lo pide (art. 17) y
    # no guardarla indefinidamente (art. 5.1.e). Esta tabla es inmutable por
    # tres disparadores que hacen fallar UPDATE, DELETE y TRUNCATE, así que no
    # es que fuera difícil borrarla: la base de datos lo rechazaba. Las dos
    # garantías se peleaban y había que ceder en una.
    #
    # Cede la IP. Lo que el rastro tiene que decir es quién hizo qué y cuándo,
    # y eso lo dice `actor`, que además está amparado por el propio art. 34.9.
    # La IP añadía poco a ese trabajo y traía el problema entero. Para
    # investigar un acceso raro están los registros del servidor web, que sí
    # caducan solos.
    #
    # Ojo con el malentendido fácil: los cuatro años de conservación del art.
    # 34.9 son de los fichajes, no de esto.

    class Meta:
        verbose_name = _("audit entry")
        verbose_name_plural = _("audit trail")
        ordering = ["-at"]
        indexes = [
            models.Index(fields=["tenant", "-at"]),
            models.Index(fields=["tenant", "action", "-at"]),
            models.Index(fields=["actor", "-at"]),
        ]

    def __str__(self) -> str:
        return f"{self.at:%Y-%m-%d %H:%M} {self.action} {self.actor_label}"

    def save(self, *args, **kwargs):
        """Inserts only.

        The database refuses too, and that is the guarantee that counts. This
        turns the mistake into a clear error at the line that caused it instead
        of a database exception three frames away.
        """
        if self._state.adding is False:
            raise RuntimeError(
                "The audit trail is append-only: an entry cannot be modified. "
                "If something needs correcting, record a new entry saying so."
            )
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RuntimeError(
            "The audit trail is append-only: entries are not deleted. "
            "Retention is handled by the documented policy, not by hand."
        )


class PlatformAction(models.TextChoices):
    """What an installation account did. A closed list, for the same reason."""

    COMPANY_CREATED = "COMPANY_CREATED", _("Created a company")
    COMPANY_CHANGED = "COMPANY_CHANGED", _("Changed a company's details")
    COMPANY_DEACTIVATED = "COMPANY_DEACTIVATED", _("Deactivated a company")
    COMPANY_REACTIVATED = "COMPANY_REACTIVATED", _("Reactivated a company")
    COMPANY_ADMIN_LINK_SENT = (
        "COMPANY_ADMIN_LINK_SENT",
        _("Sent a company administrator a link to set a password"),
    )
    IDENTITY_CHANGED = "IDENTITY_CHANGED", _("Changed how a company's people sign in")
    APPLICATION_AUTHORISED = "APPLICATION_AUTHORISED", _("Authorised an application")
    APPLICATION_CHANGED = "APPLICATION_CHANGED", _("Changed an application's permissions")
    APPLICATION_WITHDRAWN = "APPLICATION_WITHDRAWN", _("Withdrew an application")
    CREDENTIAL_ISSUED = "CREDENTIAL_ISSUED", _("Issued a credential")
    CREDENTIAL_REVOKED = "CREDENTIAL_REVOKED", _("Revoked a credential")
    ADMIN_CREATED = "ADMIN_CREATED", _("Created an installation account")
    ADMIN_PASSWORD_RESET = "ADMIN_PASSWORD_RESET", _("Gave an installation account a new password")
    ADMIN_DEACTIVATED = "ADMIN_DEACTIVATED", _("Deactivated an installation account")
    ADMIN_CHANGED = "ADMIN_CHANGED", _("Changed an installation account")
    ADMIN_REACTIVATED = "ADMIN_REACTIVATED", _("Reactivated an installation account")
    ADMIN_LINK_SENT = "ADMIN_LINK_SENT", _("Sent an installation account a link to set a password")
    SUPPORT_ENTERED = "SUPPORT_ENTERED", _("Entered a company as support")


class PlatformAuditEntry(models.Model):
    """One thing an installation account did.

    **Its own table, and not `AuditLog` with the company made optional.** Some of
    what the installation does has no company ---creating another installation
    account--- and `AuditLog` is scoped by company precisely so that no company
    can read another's trail. A null there would be an entry every company's
    query has to remember to exclude, in the one table where forgetting is a leak.

    What the installation does **to a company** is also written to that
    company's own trail, so its administrator can see that somebody from outside
    touched its configuration. This table is the installation's side of it.

    Append-only, with the same three triggers as `AuditLog`, and never a secret:
    that a credential or a password was issued, never what it was.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    at = models.DateTimeField(_("when"), auto_now_add=True, db_index=True)

    actor = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="platform_audit_entries",
        verbose_name=_("who"),
    )
    actor_label = models.CharField(_("who (as recorded)"), max_length=160, blank=True)

    action = models.CharField(_("action"), max_length=32, choices=PlatformAction, db_index=True)

    company = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="platform_audit_entries",
        verbose_name=_("company"),
    )
    company_label = models.CharField(_("company (as recorded)"), max_length=255, blank=True)

    target_type = models.CharField(_("type"), max_length=32, blank=True)
    target_id = models.UUIDField(_("identifier"), null=True, blank=True)
    target_label = models.CharField(_("what (as recorded)"), max_length=200, blank=True)
    changes = models.JSONField(_("changes"), default=dict, blank=True)
    note = models.CharField(_("note"), max_length=300, blank=True)

    class Meta:
        verbose_name = _("installation audit entry")
        verbose_name_plural = _("installation audit trail")
        ordering = ["-at"]

    def __str__(self) -> str:
        return f"{self.at:%Y-%m-%d %H:%M} {self.action} {self.actor_label}"

    def save(self, *args, **kwargs):
        if self._state.adding is False:
            raise RuntimeError(
                "The installation audit trail is append-only: an entry cannot be modified."
            )
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RuntimeError("The installation audit trail is append-only: entries are not deleted.")
