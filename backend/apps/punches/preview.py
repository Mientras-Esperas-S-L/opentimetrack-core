"""Cuánto tiempo de trabajo marcaría el día si se aprueba una corrección.

Quien aprueba veía «Salida 17:58 → Salida 17:20» y tenía que hacer la cuenta de
cabeza para saber qué estaba firmando: una salida que se adelanta no dice si la
jornada queda en siete horas o en nueve, ni si queda cerrada. Eso es lo que se
decide de verdad al aprobar.

Se cuenta con `build_report`, el mismo cálculo del informe del art. 34.9, sobre
los fichajes de hoy con el cambio aplicado en memoria. Nada se escribe: el
registro solo cambia al aprobar.
"""

from __future__ import annotations

from datetime import timedelta

from django.utils import timezone

from apps.common.clock import local_date_of
from apps.punches.corrections import (
    CorrectionKind,
    CorrectionStatus,
    PunchCorrection,
    build_corrected_punch,
)
from apps.punches.models import (
    CURRENT_HASH_VERSION,
    Punch,
    PunchInterval,
    PunchSource,
    PunchType,
)
from apps.punches.services import max_open_hours

#: Solo tiene sentido mientras la corrección está por aplicar. Una vez aplicada
#: o rechazada, el registro ya dice lo que hay.
PENDIENTES = {CorrectionStatus.PENDING, CorrectionStatus.AWAITING_EMPLOYEE}


def _sellado(punch: Punch) -> Punch:
    """Sellado igual que al guardarlo: sin sello, el informe marcaría el día
    como alterado fuera de la aplicación."""
    punch.hash_version = CURRENT_HASH_VERSION
    punch.hash_integrity = punch.compute_hash()
    return punch


def _hasta_ahora(punches, employee, company, ahora):
    """Cierra en este momento la jornada que sigue abierta, si sigue en curso.

    El informe cuenta como cero, y con «entrada sin salida», el día que no tiene
    salida. Para un día ya pasado es lo correcto. Para el de hoy, con la persona
    todavía trabajando, la tarjeta decía «00:00 → 00:00» y una incidencia que no
    lo es, y escondía lo que la corrección cambia de verdad.

    Devuelve los fichajes con el cierre añadido y el día de la jornada en curso,
    o `None` si no hay ninguna: una entrada más vieja que el tope es un olvido,
    no una jornada que sigue, y se queda como incidencia.
    """
    trabajo = pausa = None
    for punch in sorted(punches, key=lambda p: p.timestamp):
        if punch.interval == PunchInterval.WORK:
            trabajo = punch if punch.punch_type == PunchType.IN else None
        elif punch.interval == PunchInterval.BREAK:
            pausa = punch if punch.punch_type == PunchType.IN else None

    tope = timedelta(hours=max_open_hours(employee, company))
    if trabajo is None or ahora - trabajo.timestamp > tope:
        return punches, None

    def cierre(interval):
        return _sellado(
            Punch(
                tenant=company,
                employee=employee,
                punch_type=PunchType.OUT,
                timestamp=ahora,
                interval=interval,
                source=PunchSource.ADMIN,
            )
        )

    cierres = [cierre(PunchInterval.WORK)]
    if pausa is not None and pausa.timestamp >= trabajo.timestamp:
        cierres.append(cierre(PunchInterval.BREAK))
    return [*punches, *cierres], local_date_of(trabajo.timestamp, employee)


def worked_time_if_applied(correction: PunchCorrection) -> list[dict]:
    """Los días cuyo tiempo de trabajo cambia, antes y después.

    Vacío cuando no hay nada que prever: la corrección ya se resolvió, o el
    fichaje que pretende cambiar ya lo cambió otra, que es justo el caso en que
    aprobarla se rechaza.
    """
    from apps.reports.services import build_report

    if correction.status not in PENDIENTES:
        return []
    target = correction.target
    if target is not None and not target.is_active:
        return []

    employee = correction.employee
    zone = employee.tzinfo

    nuevo = None
    if correction.kind in {CorrectionKind.ADD, CorrectionKind.MODIFY}:
        nuevo = _sellado(build_corrected_punch(correction))

    momentos = [m for m in (target and target.timestamp, correction.proposed_timestamp) if m]
    if not momentos:
        return []
    dias = sorted({m.astimezone(zone).date() for m in momentos})
    # Un día antes: la salida de un turno de noche es de la jornada anterior.
    desde, hasta = dias[0] - timedelta(days=1), dias[-1]

    def aplicar(punches):
        quedan = [p for p in punches if target is None or p.id != target.id]
        return [*quedan, nuevo] if nuevo is not None else quedan

    comun = {
        "employee": employee,
        "company": correction.tenant,
        "date_from": desde,
        "date_to": hasta,
    }
    ahora = timezone.now()
    en_curso: dict[str, object] = {}

    def contar(clave, ajuste=None):
        def adjust(punches):
            if ajuste is not None:
                punches = ajuste(punches)
            punches, en_curso[clave] = _hasta_ahora(punches, employee, correction.tenant, ahora)
            return punches

        return build_report(**comun, adjust=adjust).rows

    antes = contar("antes")
    despues = contar("despues", aplicar)

    cambian = [
        (a, d)
        for a, d in zip(antes, despues, strict=True)
        if a.seconds != d.seconds or a.incidents != d.incidents
    ]
    # Si no cambia nada, se dice igual: «sigue en 8:00» también es información.
    if not cambian:
        cambian = [(a, d) for a, d in zip(antes, despues, strict=True) if a.day in dias]

    return [
        {
            "day": a.day.isoformat(),
            "before_seconds": a.seconds,
            "after_seconds": d.seconds,
            "before_incidents": [str(i) for i in a.incidents],
            "after_incidents": [str(i) for i in d.incidents],
            # Contado hasta ahora: la persona sigue trabajando ese día.
            "in_progress": a.day in en_curso.values(),
        }
        for a, d in cambian
    ]
