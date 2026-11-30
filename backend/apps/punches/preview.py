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

from apps.punches.corrections import (
    CorrectionKind,
    CorrectionStatus,
    PunchCorrection,
    build_corrected_punch,
)
from apps.punches.models import CURRENT_HASH_VERSION

#: Solo tiene sentido mientras la corrección está por aplicar. Una vez aplicada
#: o rechazada, el registro ya dice lo que hay.
PENDIENTES = {CorrectionStatus.PENDING, CorrectionStatus.AWAITING_EMPLOYEE}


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
        nuevo = build_corrected_punch(correction)
        # Sellado igual que al guardarlo: sin sello, el informe marcaría el día
        # como alterado fuera de la aplicación.
        nuevo.hash_version = CURRENT_HASH_VERSION
        nuevo.hash_integrity = nuevo.compute_hash()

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
    antes = build_report(**comun).rows
    despues = build_report(**comun, adjust=aplicar).rows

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
        }
        for a, d in cambian
    ]
