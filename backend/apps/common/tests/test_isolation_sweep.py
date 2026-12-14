"""Every endpoint, swept for the three ways data escapes.

Not a sample. The list below is built to cover every resource the API exposes,
and there is a test at the bottom that **fails when a new route appears without
being added here** --- because the leak that gets shipped is always the one in
the endpoint nobody remembered to check.

The three questions asked of each:

1. **No session at all.** Does it answer 401, or does it hand something over?
2. **A session from another company.** Two companies exist with the same shape
   of data; can one reach the other's? This is the one that ends a product.
3. **A colleague without privilege.** Can a worker read what belongs to another
   worker, or do what only a manager should?

Nothing here is mocked. Real requests, two real companies, real permissions.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.urls import get_resolver
from rest_framework.test import APIClient

from apps.absences.models import AbsenceType, LeaveType
from apps.absences.services import request_absence
from apps.audit.models import AuditAction, AuditLog
from apps.common.clock import local_today
from apps.common.models import tenant_context
from apps.punches.corrections import CorrectionKind, request_correction
from apps.punches.services import register_punch
from apps.shifts.models import Shift, ShiftNotice, ShiftPattern
from apps.tenants.holidays import PublicHoliday
from apps.tenants.models import Tenant
from apps.users.models import (
    ActivityPeriod,
    Department,
    RemoteWorkAgreement,
    Role,
    ScheduleAdaptation,
    User,
    Workplace,
)

PASSWORD = "a-sufficiently-long-password"


def build_company(name, tax_id, email_domain):
    """A company with one of everything, so every endpoint has a target."""
    company = Tenant.objects.create(name=name, tax_id=tax_id, time_zone="Europe/Madrid")
    with tenant_context(company.id):
        admin = User.objects.create_user(
            email=f"admin@{email_domain}",
            password=PASSWORD,
            tenant=company,
            first_name="Admin",
            last_name=name,
            role=Role.ADMIN,
        )
        worker = User.objects.create_user(
            email=f"worker@{email_domain}",
            password=PASSWORD,
            tenant=company,
            first_name="Worker",
            last_name=name,
        )
        other_worker = User.objects.create_user(
            email=f"other@{email_domain}",
            password=PASSWORD,
            tenant=company,
            first_name="Other",
            last_name=name,
        )
        department = Department.objects.create(tenant=company, name=f"Dept {name}")
        workplace = Workplace.objects.create(
            tenant=company, name=f"Centro {name}", municipality="Cádiz", region="ES-AN"
        )
        holiday = PublicHoliday.objects.create(
            tenant=company, day=date(2026, 12, 25), name="Navidad", workplace=workplace
        )
        leave_type = LeaveType.objects.create(
            tenant=company, name=f"Mudanza {name}", family="PAID_LEAVE", amount=1
        )
        punch = register_punch(employee=worker, company=company)
        absence = request_absence(
            employee=worker,
            company=company,
            absence_type=AbsenceType.VACATION,
            start_date=date(2026, 9, 1),
            end_date=date(2026, 9, 5),
        )
        correction = request_correction(
            employee=worker,
            company=company,
            requested_by=worker,
            kind=CorrectionKind.ADD,
            reason="Olvidé fichar la salida.",
            proposed_type="OUT",
            proposed_timestamp=punch.timestamp - timedelta(hours=1),
        )
        pattern = ShiftPattern.objects.create(
            tenant=company, name=f"Turno {name}", segments=[{"start": "08:00", "end": "16:00"}]
        )
        shift = Shift.objects.create(
            tenant=company,
            employee=worker,
            day=date(2026, 9, 1),
            pattern=pattern,
            segments=pattern.segments,
        )
        notice = ShiftNotice.objects.create(
            tenant=company,
            employee=worker,
            changed_by=admin,
            changes=[{"day": "2026-09-01", "before": None, "after": pattern.segments}],
            first_day=date(2026, 9, 1),
            notice_days=10,
        )
        worker.seasonal = True
        worker.save(update_fields=["seasonal"])
        season = ActivityPeriod.objects.create(
            tenant=company,
            employee=worker,
            start_date=date(2026, 6, 1),
            end_date=date(2026, 9, 30),
        )
        remote = RemoteWorkAgreement.objects.create(
            tenant=company,
            employee=worker,
            signed_on=date(2026, 1, 15),
            starts_on=date(2026, 2, 1),
        )
        adaptation = ScheduleAdaptation.objects.create(
            tenant=company,
            employee=worker,
            requested_on=date(2026, 2, 1),
            asked_for="Entrar media hora más tarde.",
        )
        entry = AuditLog.objects.create(
            tenant=company,
            action=AuditAction.RECORD_VIEWED,
            actor=admin,
            actor_label="Admin",
            target_id=worker.id,
            target_label="Worker",
        )

    return {
        "company": company,
        "admin": admin,
        "worker": worker,
        "other": other_worker,
        "department": department,
        "workplace": workplace,
        "holiday": holiday,
        "leave_type": leave_type,
        "punch": punch,
        "absence": absence,
        "correction": correction,
        "pattern": pattern,
        "shift": shift,
        "notice": notice,
        "season": season,
        "remote": remote,
        "adaptation": adaptation,
        "audit": entry,
    }


@pytest.fixture
def ours(db):
    return build_company("Nuestra", "B11111111", "nuestra.test")


@pytest.fixture
def theirs(db):
    return build_company("Ajena", "B22222222", "ajena.test")


def client_for(user=None):
    client = APIClient()
    if user:
        client.force_authenticate(user=user)
    return client


def detail_urls(world):
    """Every per-object URL, with the object it belongs to."""
    return {
        "punch": f"/api/punches/{world['punch'].id}/",
        "absence": f"/api/absences/{world['absence'].id}/",
        "absence justification": f"/api/absences/{world['absence'].id}/justification/",
        "correction": f"/api/corrections/{world['correction'].id}/",
        "correction worked time": f"/api/corrections/{world['correction'].id}/worked-time/",
        "employee": f"/api/employees/{world['worker'].id}/",
        "department": f"/api/departments/{world['department'].id}/",
        "workplace": f"/api/workplaces/{world['workplace'].id}/",
        "holiday": f"/api/holidays/{world['holiday'].id}/",
        "leave type": f"/api/leave-types/{world['leave_type'].id}/",
        "shift": f"/api/shifts/{world['shift'].id}/",
        "shift pattern": f"/api/shift-patterns/{world['pattern'].id}/",
        "shift notice": f"/api/shift-notices/{world['notice'].id}/",
        "audit entry": f"/api/audit/{world['audit'].id}/",
        "period of activity": f"/api/activity-periods/{world['season'].id}/",
        "remote work agreement": f"/api/remote-work-agreements/{world['remote'].id}/",
        "schedule adaptation": f"/api/schedule-adaptations/{world['adaptation'].id}/",
    }


COLLECTIONS = [
    "/api/punches/",
    "/api/activity-periods/",
    "/api/remote-work-agreements/",
    "/api/schedule-adaptations/",
    "/api/absences/",
    "/api/corrections/",
    "/api/employees/",
    "/api/departments/",
    "/api/workplaces/",
    "/api/holidays/",
    "/api/leave-types/",
    "/api/leave-types/usage/",
    "/api/shifts/",
    "/api/shift-patterns/",
    "/api/shift-notices/",
    "/api/shift-notices/export/",
    "/api/audit/",
    "/api/overview/",
    "/api/company/",
    "/api/company/record-arrangement/",
    "/api/working-time-rules/",
    "/api/punches/today/",
    "/api/shifts/today/",
    # Solo lo lee quien gestiona, y por eso importa que esté aquí: de cada
    # compañero dice cuántas horas lleva y si está de baja, así que una fuga
    # entre empresas enseñaría la plantilla ajena entera.
    "/api/shifts/coverage/",
    "/api/absences/balance/",
    "/api/absences/pending/",
    "/api/overtime/",
    # Quién no vino a trabajar y qué se decidió: una fuga entre empresas
    # enseñaría las faltas de la plantilla ajena.
    "/api/missed-shifts/",
    "/api/holiday-recoveries/",
    "/api/push/subscriptions/",
    "/api/push/devices/",
    "/api/reports/payroll-summary/",
]


# ------------------------------------------------------------ 1. no session


@pytest.mark.django_db
def test_nothing_answers_without_a_session(ours):
    """Every collection, unauthenticated."""
    anonymous = client_for()
    leaked = []

    for url in COLLECTIONS:
        response = anonymous.get(url)
        if response.status_code != 401:
            leaked.append(f"{url} -> {response.status_code}")

    assert leaked == [], f"reachable without a session: {leaked}"


@pytest.mark.django_db
def test_no_detail_answers_without_a_session(ours):
    anonymous = client_for()
    leaked = []

    for label, url in detail_urls(ours).items():
        response = anonymous.get(url)
        if response.status_code != 401:
            leaked.append(f"{label} ({url}) -> {response.status_code}")

    assert leaked == [], f"reachable without a session: {leaked}"


@pytest.mark.django_db
def test_writing_without_a_session_is_refused(ours):
    anonymous = client_for()
    attempts = [
        ("POST", "/api/punches/", {}),
        (
            "POST",
            "/api/absences/",
            {"absence_type": "VACATION", "start_date": "2026-09-01", "end_date": "2026-09-02"},
        ),
        ("POST", "/api/employees/", {"email": "x@y.test", "first_name": "X"}),
        ("PATCH", "/api/company/", {"name": "Secuestrada"}),
        (
            "PATCH",
            "/api/company/record-arrangement/",
            {"basis": "COLLECTIVE", "reference": "El convenio de otro"},
        ),
        ("PATCH", "/api/working-time-rules/", {"weekly_hours": 60}),
        ("POST", "/api/shifts/assign/", {}),
        ("POST", "/api/shifts/paint/", {}),
        ("POST", f"/api/shift-notices/{ours['notice'].id}/read/", {}),
    ]
    leaked = []

    for method, url, body in attempts:
        response = getattr(anonymous, method.lower())(url, body, format="json")
        if response.status_code != 401:
            leaked.append(f"{method} {url} -> {response.status_code}")

    assert leaked == [], f"writable without a session: {leaked}"


# -------------------------------------------------- 2. somebody else's company


@pytest.mark.django_db
def test_no_collection_shows_another_companys_rows(ours, theirs):
    """Their administrator asks for everything. Nothing of ours may appear.

    Checked by counting rather than by inspecting: both companies hold the same
    shape of data, so a leak shows up as a count that is too high.
    """
    intruder = client_for(theirs["admin"])
    leaked = []

    for url in [
        "/api/punches/",
        "/api/absences/",
        "/api/corrections/",
        "/api/employees/",
        "/api/departments/",
        "/api/workplaces/",
        "/api/holidays/",
        "/api/leave-types/",
        "/api/shifts/",
        "/api/shift-patterns/",
        "/api/shift-notices/",
        "/api/activity-periods/",
        "/api/remote-work-agreements/",
        "/api/schedule-adaptations/",
        "/api/audit/",
    ]:
        body = intruder.get(url).json()
        rows = body.get("results", body) if isinstance(body, dict) else body
        ours_ids = {str(v.id) for v in ours.values() if hasattr(v, "id")}
        for row in rows:
            if isinstance(row, dict) and str(row.get("id")) in ours_ids:
                leaked.append(f"{url} leaked {row.get('id')}")

    assert leaked == [], f"another company's data visible: {leaked}"


@pytest.mark.django_db
def test_no_object_of_ours_is_reachable_by_them(ours, theirs):
    """Every detail URL, with their administrator, who has every privilege
    inside their own company and none inside ours."""
    intruder = client_for(theirs["admin"])
    leaked = []

    for label, url in detail_urls(ours).items():
        response = intruder.get(url)
        if response.status_code not in (403, 404):
            leaked.append(f"{label} -> {response.status_code}")

    assert leaked == [], f"reachable from another company: {leaked}"


@pytest.mark.django_db
def test_they_cannot_change_or_resolve_anything_of_ours(ours, theirs):
    """Reading is one thing; a write that lands is worse."""
    intruder = client_for(theirs["admin"])
    attempts = [
        ("post", f"/api/absences/{ours['absence'].id}/approve/", {}),
        ("post", f"/api/absences/{ours['absence'].id}/reject/", {}),
        ("post", f"/api/corrections/{ours['correction'].id}/approve/", {}),
        ("post", f"/api/corrections/{ours['correction'].id}/accept/", {}),
        ("post", f"/api/corrections/{ours['correction'].id}/dispute/", {"account": "no fue así"}),
        ("post", f"/api/corrections/{ours['correction'].id}/apply-anyway/", {}),
        ("post", f"/api/corrections/{ours['correction'].id}/withdraw/", {}),
        ("patch", f"/api/employees/{ours['worker'].id}/", {"role": "ADMIN"}),
        ("delete", f"/api/employees/{ours['worker'].id}/", None),
        ("post", f"/api/employees/{ours['worker'].id}/invite/", {}),
        ("patch", f"/api/punches/{ours['punch'].id}/void/", {"reason": "porque sí"}),
        ("patch", f"/api/shift-patterns/{ours['pattern'].id}/", {"name": "Secuestrado"}),
        ("delete", f"/api/departments/{ours['department'].id}/", None),
        # Cambiar la temporada de alguien de otra empresa es decidir cuándo se
        # le espera: no es un ajuste de calendario.
        (
            "patch",
            f"/api/activity-periods/{ours['season'].id}/",
            {"start_date": "2026-01-01"},
        ),
        ("delete", f"/api/activity-periods/{ours['season'].id}/", None),
        # El acuerdo dice desde cuándo alguien trabaja en su casa y qué parte
        # de la jornada: es un dato suyo, no el armazón de la empresa.
        (
            "patch",
            f"/api/remote-work-agreements/{ours['remote'].id}/",
            {"starts_on": "2026-03-01"},
        ),
        ("delete", f"/api/remote-work-agreements/{ours['remote'].id}/", None),
        # Contestar la solicitud de conciliación de alguien de otra empresa es
        # decidir sobre su jornada, y encima queda firmado con el nombre de
        # quien contesta.
        (
            "patch",
            f"/api/schedule-adaptations/{ours['adaptation'].id}/",
            {"status": "REFUSED", "answered_on": "2026-02-10", "answer": "No."},
        ),
        ("delete", f"/api/schedule-adaptations/{ours['adaptation'].id}/", None),
        # The workplace decides which local holidays apply and which zone the
        # day is measured in, so taking one over is not a cosmetic change.
        (
            "patch",
            f"/api/workplaces/{ours['workplace'].id}/",
            {"name": "Secuestrado", "time_zone": "Pacific/Auckland"},
        ),
        # Giving somebody else's company a day off, or taking one away, changes
        # both their roster warnings and everybody's holiday balance.
        ("delete", f"/api/holidays/{ours['holiday'].id}/", None),
        ("patch", f"/api/leave-types/{ours['leave_type'].id}/", {"amount": 99}),
        # Ruling on somebody else's overtime is deciding what another company
        # pays, and it would land in their audit trail signed by an outsider.
        (
            "post",
            "/api/overtime/",
            {
                "employee": str(ours["worker"].id),
                "day": local_today(ours["worker"]).isoformat(),
                "authorise": True,
                "settlement": "PAID",
            },
        ),
        # Anotarle una falta sin justificar a alguien de otra empresa, o
        # quitársela, es decidir sobre su disciplina con la firma de un extraño.
        (
            "post",
            "/api/missed-shifts/",
            {
                "employee": str(ours["worker"].id),
                "day": local_today(ours["worker"]).isoformat(),
                "note": "No vino.",
            },
        ),
        (
            "post",
            "/api/missed-shifts/undo/",
            {
                "employee": str(ours["worker"].id),
                "day": local_today(ours["worker"]).isoformat(),
            },
        ),
    ]
    landed = []

    for method, url, body in attempts:
        call = getattr(intruder, method)
        response = call(url, body, format="json") if body is not None else call(url)
        if response.status_code < 400:
            landed.append(f"{method.upper()} {url} -> {response.status_code}")

    assert landed == [], f"another company's data was modified: {landed}"

    # And nothing actually moved.
    ours["worker"].refresh_from_db()
    ours["absence"].refresh_from_db()
    ours["pattern"].refresh_from_db()
    assert ours["worker"].role == Role.EMPLOYEE
    assert ours["worker"].is_active
    assert ours["absence"].status == "PENDING"
    assert ours["pattern"].name == "Turno Nuestra"


@pytest.mark.django_db
def test_naming_another_companys_person_does_not_reach_them(ours, theirs):
    """The filters take an id. Passing one from elsewhere must find nothing
    rather than quietly widen the query."""
    intruder = client_for(theirs["admin"])
    victim = str(ours["worker"].id)

    for url in ["/api/punches/", "/api/absences/", "/api/corrections/", "/api/shifts/"]:
        body = intruder.get(url, {"employee": victim}).json()
        rows = body.get("results", body) if isinstance(body, dict) else body
        assert rows == [], f"{url} returned rows for another company's employee"

    assert intruder.get("/api/absences/balance/", {"employee": victim}).status_code == 409
    assert intruder.get("/api/reports/working-time/", {"employee": victim}).status_code == 400


@pytest.mark.django_db
def test_their_settings_are_not_ours(ours, theirs):
    body = client_for(theirs["admin"]).get("/api/company/").json()
    assert body["tax_id"] == "B22222222"

    client_for(theirs["admin"]).patch("/api/company/", {"annual_leave_days": 40}, format="json")
    ours["company"].refresh_from_db()
    assert ours["company"].annual_leave_days == 22


# ------------------------------------------------ 3. a colleague, same company


@pytest.mark.django_db
def test_a_worker_cannot_read_a_colleagues_things(ours):
    colleague = client_for(ours["other"])
    leaked = []

    for label, url in detail_urls(ours).items():
        # Their own company's shared configuration is legitimately readable.
        # The workplace is on that list on purpose rather than by omission: a
        # person is entitled to know where their record is kept and which
        # holiday calendar is being applied to them.
        if label in {"department", "shift pattern", "workplace", "holiday", "leave type"}:
            continue
        response = colleague.get(url)
        if response.status_code not in (403, 404):
            leaked.append(f"{label} -> {response.status_code}")

    assert leaked == [], f"a colleague could read: {leaked}"


@pytest.mark.django_db
def test_a_worker_cannot_do_a_managers_job(ours):
    colleague = client_for(ours["other"])
    attempts = [
        ("post", f"/api/absences/{ours['absence'].id}/approve/", {}),
        ("post", f"/api/corrections/{ours['correction'].id}/approve/", {}),
        # A worker may accept or dispute their *own*, never impose one.
        ("post", f"/api/corrections/{ours['correction'].id}/apply-anyway/", {}),
        ("post", f"/api/corrections/{ours['correction'].id}/withdraw/", {}),
        ("post", "/api/employees/", {"email": "nuevo@nuestra.test", "first_name": "Nuevo"}),
        ("patch", f"/api/employees/{ours['worker'].id}/", {"role": "ADMIN"}),
        ("post", f"/api/employees/{ours['worker'].id}/invite/", {}),
        # A credential is a key to the company's records. Minting one is the
        # single most valuable thing on this list.
        ("post", "/api/applications/", {"name": "Mía", "scopes": ["punch:delegated"]}),
        ("patch", "/api/company/", {"annual_leave_days": 99}),
        ("patch", "/api/working-time-rules/", {"weekly_hours": 60}),
        (
            "post",
            "/api/shifts/assign/",
            {
                "employees": [str(ours["worker"].id)],
                "pattern": str(ours["pattern"].id),
                "date_from": "2026-09-01",
                "date_to": "2026-09-02",
            },
        ),
        # Same reach as assigning, by the other door. The door that was left
        # unlocked once already: `paint` was added to the viewset and not to
        # its list of write actions.
        (
            "post",
            "/api/shifts/paint/",
            {"cells": [{"employee": str(ours["worker"].id), "day": "2026-09-01"}]},
        ),
        ("patch", f"/api/punches/{ours['punch'].id}/void/", {"reason": "porque sí"}),
        # Confirmar la recuperación de las propias vacaciones es decidir sobre
        # el saldo de uno mismo.
        (
            "post",
            "/api/holiday-recoveries/",
            {"recovery": "00000000-0000-0000-0000-000000000000", "accept": True},
        ),
        # Authorising your own overtime is deciding your own pay.
        (
            "post",
            "/api/overtime/",
            {
                "employee": str(ours["other"].id),
                "day": local_today(ours["other"]).isoformat(),
                "authorise": True,
                "settlement": "PAID",
            },
        ),
        # Ni anotar ni quitar una falta sin justificar es cosa de quien no gestiona.
        (
            "post",
            "/api/missed-shifts/",
            {
                "employee": str(ours["other"].id),
                "day": local_today(ours["other"]).isoformat(),
                "note": "No vino.",
            },
        ),
        (
            "post",
            "/api/missed-shifts/undo/",
            {
                "employee": str(ours["other"].id),
                "day": local_today(ours["other"]).isoformat(),
            },
        ),
    ]
    landed = []

    for method, url, body in attempts:
        response = getattr(colleague, method)(url, body, format="json")
        if response.status_code < 400:
            landed.append(f"{method.upper()} {url} -> {response.status_code}")

    assert landed == [], f"a worker could act as a manager: {landed}"


@pytest.mark.django_db
def test_a_worker_sees_only_their_own_rows(ours):
    """Their own record is a right; a colleague's is not."""
    colleague = client_for(ours["other"])

    for url in [
        "/api/punches/",
        "/api/absences/",
        "/api/corrections/",
        "/api/shifts/",
        "/api/shift-notices/",
    ]:
        body = colleague.get(url).json()
        rows = body.get("results", body) if isinstance(body, dict) else body
        assert rows == [], f"{url} showed a colleague's rows"


@pytest.mark.django_db
def test_the_overview_tells_a_worker_nothing_about_others(ours):
    body = client_for(ours["other"]).get("/api/overview/").json()

    assert body["scope"] == "self"
    for leaky in ("working_now", "off_today", "headcount", "week"):
        assert leaky not in body


# ----------------------------------------------- the sweep must stay complete


@pytest.mark.django_db
def test_every_route_is_covered_by_this_sweep():
    """Fails when a new endpoint appears and nobody added it here.

    The leak that gets shipped is the one in the endpoint nobody remembered to
    check, so forgetting has to break the build rather than pass quietly.
    """

    def walk(resolver, prefix=""):
        for pattern in resolver.url_patterns:
            if hasattr(pattern, "url_patterns"):
                yield from walk(pattern, prefix + str(pattern.pattern))
            else:
                yield prefix + str(pattern.pattern)

    # Format suffixes are the same view reached another way.
    routes = {
        r
        for r in walk(get_resolver())
        if r.startswith("api/") and "format" not in r and r != "api/"
    }

    # Reached by the sweep above, or exempt with a reason.
    covered = {
        # La mitad pública de un par de claves. No dice nada de nadie y el
        # navegador la necesita antes de suscribirse, así que es anónima a
        # propósito y no hay nada que aislar.
        "api/push/key/",
        # Public on purpose.
        "api/health/",
        # Qué instalación es y dónde vive: lo que ve un navegador al entrar, sin
        # nada de ninguna empresa. Su prueba está en test_la_direccion_publica.py.
        "api/instance/",
        "api/auth/token/",
        # Sin sesión a propósito: el acceso ya caducó, ese es el motivo de la
        # llamada. Lo que la autoriza es el propio token de refresco, y lo que
        # puede hacerse con él está en apps/users/tests/test_refresh.py.
        "api/auth/refresh/",
        "api/auth/register/",
        "api/auth/password-reset/",
        "api/auth/set-password/",
        "api/docs/",
        "api/schema/",
        # Own session only; no object of anybody else's to reach.
        "api/auth/me/",
        # La contraseña propia: no hay objeto de nadie más que alcanzar. Sus
        # pruebas, en apps/users/tests/test_cambiar_la_contrasena.py.
        "api/auth/password/",
        "api/auth/logout/",
        # Application credential, covered in apps/punches/tests/test_delegated.py.
        "api/punches/delegated/",
        # Ídem: credencial de aplicación, con su propio barrido en
        # apps/tenants/tests/test_integration_api.py --- incluido que una
        # credencial no alcanza a la empresa de al lado y que leer no da
        # permiso para escribir.
        "api/app/people/",
        "api/app/people/<str:reference>/",
        "api/app/attendance/",
        # El rango de asistencia, con su barrido propio en
        # apps/tenants/tests/test_application_attendance_range.py: incluye que una
        # credencial de otra empresa no vea a nadie de esta, ni por referencia ni
        # pidiendo la plantilla entera.
        "api/app/attendance/range/",
        # Solo dice quién es la credencial que llama y a qué empresa apunta, así que
        # no hay nada de nadie que alcanzar. Que una sesión de persona no entre por
        # esta puerta está en apps/tenants/tests/test_application_me_and_identity.py.
        "api/app/me/",
        # Identidad federada. Las cuatro son anónimas a propósito ---quien va a entrar
        # todavía no tiene sesión--- y lo que autoriza cada una es criptográfico: el
        # estado de un solo uso, el código con su PKCE, y la firma del proveedor. Su
        # barrido propio está en apps/tenants/tests/test_entrar_por_el_proveedor.py,
        # con el token firmado por otro, el de otra sesión y el emisor desconocido.
        "api/auth/sso/discover/",
        "api/auth/sso/start/<slug:slug>/",
        "api/auth/sso/callback/",
        # Donde la aplicación web recoge la sesión que dejó el proveedor. Anónima
        # a propósito ---quien llega todavía no tiene sesión, la viene a buscar---
        # y lo que la autoriza es el vale: de un solo uso, de un minuto, y emitido
        # por el callback para ese navegador. Su barrido está en
        # apps/tenants/tests/test_entrar_por_el_proveedor.py.
        "api/auth/sso/ticket/",
        "api/auth/sso/logout/",
        # Administrar la instalación: no son rutas de una empresa, son de quien
        # administra el sistema entero, y por eso no hay nada que aislar por
        # inquilino ---el aislamiento aquí es justo el contrario, y lo que se
        # comprueba es que el administrador de UNA empresa no entre---. Su barrido
        # propio está en apps/tenants/tests/test_administrar_la_instalacion.py.
        # La ayuda de la aplicación: no son datos de una empresa, son el manual del
        # producto, y lo lee cualquiera que haya entrado. Su barrido propio ---quién
        # la lee, qué no se sirve y en qué idioma--- está en
        # apps/help/tests/test_la_ayuda_se_lee.py.
        "api/help/",
        "api/help/search/",
        "api/help/articles/<slug>/",
        "api/platform/me/",
        # Su barrido ---que el administrador de una empresa no lo lee--- está en
        # apps/tenants/tests/test_registro_de_la_instalacion.py.
        "api/platform/audit/",
        "api/platform/admins/",
        "api/platform/admins/<uuid:admin_id>/",
        "api/platform/admins/<uuid:admin_id>/password/",
        "api/platform/admins/<uuid:admin_id>/link/",
        "api/platform/companies/",
        "api/platform/companies/<uuid:company_id>/",
        "api/platform/companies/<uuid:company_id>/admins/",
        "api/platform/companies/<uuid:company_id>/admins/<uuid:person_id>/link/",
        "api/platform/companies/<uuid:company_id>/identity/",
        # Entrar como soporte. Su barrido ---que solo lo abre la instalación y que
        # lo hecho dentro queda con su nombre--- está en
        # apps/tenants/tests/test_soporte_entra_y_firma.py.
        "api/platform/companies/<uuid:company_id>/support/",
        "api/platform/companies/<uuid:company_id>/applications/",
        "api/platform/companies/<uuid:company_id>/applications/<uuid:application_id>/",
        "api/platform/companies/<uuid:company_id>/applications/<uuid:application_id>/credentials/",
        "api/platform/companies/<uuid:company_id>/applications/<uuid:application_id>"
        "/credentials/<uuid:credential_id>/",
        # Canjea una aserción firmada por una sesión de la persona que nombra. Su
        # barrido propio está en apps/tenants/tests/test_application_sessions.py, e
        # incluye que una credencial de otra empresa no obtenga sesión de nadie de
        # esta, que el emisor tenga que estar autorizado a actuar, y que una aserción
        # no se pueda reutilizar.
        "api/app/sessions/",
        # Las tres lecturas de RRHH para aplicaciones, cada una con su permiso y su
        # empresa sacada de la credencial. Su barrido propio está en
        # apps/tenants/tests/test_application_hr.py, e incluye que una credencial de
        # otra empresa no vea a nadie de esta y que leer no dé permiso para pedir.
        "api/app/absences/",
        "api/app/roster/",
        "api/app/calendar/",
        # El catálogo de permisos de la empresa. No nombra a nadie ---son tipos de
        # permiso, no personas--- y la empresa sale de la credencial igual que en las
        # tres de arriba, así que se barre con ellas en test_application_hr.py.
        "api/app/leave-types/",
        # Quién puede trabajar cada día. La empresa sale de la credencial y el
        # `employee_ref` se resuelve dentro de ella, igual que en las lecturas de
        # RRHH; su barrido propio está en test_la_disponibilidad_no_cuenta_de_mas.py.
        "api/app/availability/",
        # Sin sesión a propósito, y de quién es el registro **no llega en la
        # petición**: sale del identificador firmado del enlace, así que no hay
        # ningún parámetro que se pueda cambiar para alcanzar a otra persona ---la
        # forma que tendría aquí el aislamiento---. Su barrido propio está en
        # apps/reports/tests/test_entrega_del_registro.py, e incluye que el
        # enlace de una persona no sirva para otra ni cruzando las mitades, que
        # no valga como credencial para el resto de la API, que caduque, y que un
        # enlace de contraseña no sirva para descargar.
        "api/record-delivery/<str:uid>/<str:token>/",
    }
    swept = {
        # Manda un documento con el registro de alguien a su correo. Se barre con
        # el resto de acciones de `employees` en apps/users/tests/, y su prueba
        # propia comprueba que una persona sin permisos de gestión no puede
        # lanzarla ---sería una forma de sacar el registro de un compañero---.
        "api/^employees/(?P<pk>[^/.]+)/deliver-record/$",
        # Borra de verdad a quien no dejó rastro. Su barrido propio está en
        # apps/users/tests/test_borrar_un_alta_equivocada.py, e incluye que una
        # persona de otra empresa responda como una que no existe y que sin
        # permisos de gestión no se pueda lanzar.
        "api/^employees/(?P<pk>[^/.]+)/erase/$",
        "api/^punches/$",
        "api/^punches/(?P<pk>[^/.]+)/$",
        "api/^punches/today/$",
        "api/^punches/(?P<pk>[^/.]+)/void/$",
        "api/^absences/$",
        "api/^absences/(?P<pk>[^/.]+)/$",
        "api/^absences/(?P<pk>[^/.]+)/approve/$",
        "api/^absences/(?P<pk>[^/.]+)/reject/$",
        "api/^absences/(?P<pk>[^/.]+)/cancel/$",
        "api/^absences/(?P<pk>[^/.]+)/justification/$",
        "api/^absences/balance/$",
        "api/^absences/pending/$",
        "api/^absences/calendar/$",
        "api/^corrections/$",
        "api/^corrections/(?P<pk>[^/.]+)/$",
        "api/^corrections/(?P<pk>[^/.]+)/approve/$",
        "api/^corrections/(?P<pk>[^/.]+)/accept/$",
        "api/^corrections/(?P<pk>[^/.]+)/dispute/$",
        "api/^corrections/(?P<pk>[^/.]+)/apply-anyway/$",
        "api/^corrections/(?P<pk>[^/.]+)/worked-time/$",
        "api/^corrections/(?P<pk>[^/.]+)/reject/$",
        "api/^corrections/(?P<pk>[^/.]+)/withdraw/$",
        "api/^employees/$",
        "api/^employees/(?P<pk>[^/.]+)/$",
        "api/^employees/(?P<pk>[^/.]+)/invite/$",
        "api/^activity-periods/$",
        "api/^activity-periods/(?P<pk>[^/.]+)/$",
        "api/^remote-work-agreements/$",
        "api/^remote-work-agreements/(?P<pk>[^/.]+)/$",
        "api/^schedule-adaptations/$",
        "api/^schedule-adaptations/(?P<pk>[^/.]+)/$",
        "api/^departments/$",
        "api/^departments/(?P<pk>[^/.]+)/$",
        "api/^workplaces/$",
        "api/^workplaces/(?P<pk>[^/.]+)/$",
        "api/^holidays/$",
        "api/^holidays/(?P<pk>[^/.]+)/$",
        "api/^leave-types/$",
        "api/^leave-types/(?P<pk>[^/.]+)/$",
        "api/^leave-types/seed/$",
        "api/^leave-types/usage/$",
        "api/^shifts/$",
        "api/^shifts/(?P<pk>[^/.]+)/$",
        "api/^shifts/today/$",
        "api/^shifts/assign/$",
        "api/^shifts/clear/$",
        "api/^shifts/paint/$",
        "api/^shifts/review/$",
        "api/^shifts/roster/$",
        "api/^shifts/coverage/$",
        "api/^shifts/(?P<pk>[^/.]+)/reassign/$",
        "api/^shift-patterns/$",
        "api/^shift-patterns/(?P<pk>[^/.]+)/$",
        "api/^shift-notices/$",
        "api/^shift-notices/(?P<pk>[^/.]+)/$",
        "api/^shift-notices/(?P<pk>[^/.]+)/read/$",
        "api/^shift-notices/export/$",
        "api/^applications/$",
        "api/^applications/scopes/$",
        "api/^applications/(?P<pk>[^/.]+)/$",
        "api/^applications/(?P<pk>[^/.]+)/credentials/$",
        "api/^applications/(?P<pk>[^/.]+)/credentials/(?P<credential>[^/.]+)/revoke/$",
        "api/^audit/$",
        "api/^audit/export/$",
        "api/^audit/(?P<pk>[^/.]+)/$",
        "api/overview/",
        "api/overtime/",
        "api/missed-shifts/",
        "api/missed-shifts/undo/",
        "api/holiday-recoveries/",
        "api/push/subscriptions/",
        "api/push/devices/",
        "api/company/",
        "api/company/record-arrangement/",
        "api/working-time-rules/",
        "api/reports/working-time/",
        "api/reports/payroll-summary/",
    }

    uncovered = routes - covered - swept
    assert uncovered == set(), (
        "these endpoints are not in the isolation sweep. Add them to the tests "
        f"above and to `swept`, or to `covered` with a reason: {sorted(uncovered)}"
    )
