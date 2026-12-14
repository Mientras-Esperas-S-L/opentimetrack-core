"""Turnos sin fichar: la cola de administración y la falta sin justificar.

Lo leen y lo deciden quienes responden de la persona ---el mismo alcance que
gobierna quién ve el registro de quién--- y nunca sobre uno mismo si hay otra
persona que pueda hacerlo.
"""

from __future__ import annotations

from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.models import AuditAction
from apps.audit.services import record
from apps.common.exceptions import BusinessRuleError
from apps.common.permissions import IsManagerOrAdmin
from apps.common.scope import person_in_scope, visible_people
from apps.punches.missed import (
    mark_unjustified,
    pending_missed_shifts,
    undo_unjustified,
    unjustified_missed_shifts,
)


class MissedShiftDecisionSerializer(serializers.Serializer):
    employee = serializers.UUIDField()
    day = serializers.DateField()
    note = serializers.CharField(max_length=200)


class MissedShiftUndoSerializer(serializers.Serializer):
    employee = serializers.UUIDField()
    day = serializers.DateField()


def _person(request, pk):
    person = person_in_scope(request.user, pk)
    if person is None:
        raise BusinessRuleError(
            code="unknown_employee", message="That person is not in this company."
        )
    return person


@extend_schema(tags=["missed-shifts"])
class MissedShiftView(APIView):
    """Los turnos sin fichar por resolver, y las faltas sin justificar ya anotadas."""

    permission_classes = [IsManagerOrAdmin]

    @extend_schema(responses={200: dict})
    def get(self, request):
        company = request.user.tenant
        scope = visible_people(request.user)
        return Response(
            {
                "pending": pending_missed_shifts(company=company, scope=scope),
                "unjustified": unjustified_missed_shifts(company=company, scope=scope),
            }
        )

    @extend_schema(request=MissedShiftDecisionSerializer, responses={200: dict})
    def post(self, request):
        form = MissedShiftDecisionSerializer(data=request.data)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        person = _person(request, data["employee"])

        decision = mark_unjustified(
            employee=person,
            company=request.user.tenant,
            day=data["day"],
            decided_by=request.user,
            note=data["note"],
        )
        record(
            action=AuditAction.MISSED_SHIFT_UNJUSTIFIED,
            actor=request.user,
            target=person,
            target_type="user",
            target_label=person.get_full_name(),
            changes={
                "day": decision.day.isoformat(),
                "decided_alone": decision.decided_alone,
            },
            note=decision.note,
        )
        return Response({"day": decision.day.isoformat(), "decided_alone": decision.decided_alone})


@extend_schema(tags=["missed-shifts"])
class MissedShiftUndoView(APIView):
    """Deshace una falta sin justificar. El turno vuelve a la cola."""

    permission_classes = [IsManagerOrAdmin]

    @extend_schema(request=MissedShiftUndoSerializer, responses={200: dict})
    def post(self, request):
        form = MissedShiftUndoSerializer(data=request.data)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        person = _person(request, data["employee"])

        decision = undo_unjustified(
            employee=person, company=request.user.tenant, day=data["day"], undone_by=request.user
        )
        record(
            action=AuditAction.MISSED_SHIFT_REOPENED,
            actor=request.user,
            target=person,
            target_type="user",
            target_label=person.get_full_name(),
            changes={
                "day": decision.day.isoformat(),
                "note": decision.note,
                "decided_by": decision.decided_by.get_full_name() if decision.decided_by else "",
            },
        )
        return Response({"day": decision.day.isoformat()})
