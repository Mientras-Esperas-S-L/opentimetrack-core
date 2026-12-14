"""Root URLs.

Convention: everything hangs off /api/. The /api/v1/ version prefix is reserved
and omitted while only one version exists.
"""

from django.conf import settings
from django.contrib import admin
from django.urls import include, path, re_path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from rest_framework.routers import DefaultRouter

from apps.absences.recovery_views import HolidayRecoveryView
from apps.absences.views import AbsenceViewSet, LeaveTypeViewSet
from apps.audit.views import AuditLogViewSet
from apps.common.views import HealthView, InstanceView
from apps.help.views import HelpArticleView, HelpIndexView, HelpSearchView
from apps.notifications.views import NativePushDeviceView, PushKeyView, PushSubscriptionView
from apps.punches.correction_views import CorrectionViewSet
from apps.punches.delegated import DelegatedPunchView
from apps.punches.missed_views import MissedShiftUndoView, MissedShiftView
from apps.punches.overtime_views import OvertimeView
from apps.punches.views import PunchViewSet
from apps.reports.delivery import RecordDeliveryView
from apps.reports.overview import OverviewView
from apps.reports.views import PayrollSummaryView, ReportView
from apps.shifts.notice_views import ShiftNoticeViewSet
from apps.shifts.views import ShiftPatternViewSet, ShiftViewSet, WorkingTimeRulesView
from apps.tenants.application_views import ApplicationViewSet
from apps.tenants.attendance_api import ApplicationAttendanceRangeView, ApplicationAttendanceView
from apps.tenants.hr_api import (
    ApplicationAbsencesView,
    ApplicationAvailabilityView,
    ApplicationCalendarView,
    ApplicationLeaveTypesView,
    ApplicationRosterView,
)
from apps.tenants.me_api import ApplicationMeView
from apps.tenants.people_api import ApplicationPeopleView, ApplicationPersonView
from apps.tenants.platform_views import (
    CompaniesView,
    CompanyAdminLinkView,
    CompanyAdminsView,
    CompanyApplicationsView,
    CompanyApplicationView,
    CompanyCredentialsView,
    CompanyCredentialView,
    CompanyIdentityView,
    CompanySupportView,
    PlatformAdminLinkView,
    PlatformAdminPasswordView,
    PlatformAdminsView,
    PlatformAdminView,
    PlatformAuditView,
    PlatformCompanyView,
    WhoAmIView,
)
from apps.tenants.session_api import ApplicationSessionView
from apps.tenants.sso_views import (
    SsoBackChannelLogoutView,
    SsoCallbackView,
    SsoDiscoverView,
    SsoStartView,
    SsoTicketView,
)
from apps.tenants.views import CompanyView, PublicHolidayViewSet, RecordArrangementView
from apps.users.views import (
    ActivityPeriodViewSet,
    DepartmentViewSet,
    MeView,
    PasswordChangeView,
    PasswordResetRequestView,
    PasswordSetView,
    RefreshView,
    RemoteWorkAgreementViewSet,
    ScheduleAdaptationViewSet,
    SignInView,
    SignOutView,
    SignUpView,
    UserViewSet,
    WorkplaceViewSet,
)

router = DefaultRouter()
router.register("employees", UserViewSet, basename="employee")
router.register("departments", DepartmentViewSet, basename="department")
router.register("activity-periods", ActivityPeriodViewSet, basename="activity-period")
router.register(
    "remote-work-agreements", RemoteWorkAgreementViewSet, basename="remote-work-agreement"
)
router.register("schedule-adaptations", ScheduleAdaptationViewSet, basename="schedule-adaptation")
router.register("punches", PunchViewSet, basename="punch")
router.register("corrections", CorrectionViewSet, basename="correction")
router.register("absences", AbsenceViewSet, basename="absence")
router.register("shift-patterns", ShiftPatternViewSet, basename="shift-pattern")
router.register("shifts", ShiftViewSet, basename="shift")
router.register("shift-notices", ShiftNoticeViewSet, basename="shift-notice")
router.register("workplaces", WorkplaceViewSet, basename="workplace")
router.register("holidays", PublicHolidayViewSet, basename="holiday")
router.register("leave-types", LeaveTypeViewSet, basename="leave-type")
router.register("audit", AuditLogViewSet, basename="audit")
router.register("applications", ApplicationViewSet, basename="application")

auth_patterns = [
    path("register/", SignUpView.as_view(), name="register"),
    path("token/", SignInView.as_view(), name="token"),
    path("refresh/", RefreshView.as_view(), name="refresh"),
    path("logout/", SignOutView.as_view(), name="logout"),
    path("me/", MeView.as_view(), name="me"),
    # Identidad federada: descubrir, empezar, volver, y que el proveedor nos diga
    # que una sesión se acabó. Ver apps/tenants/sso.py.
    path("sso/discover/", SsoDiscoverView.as_view(), name="sso-discover"),
    path("sso/start/<slug:slug>/", SsoStartView.as_view(), name="sso-start"),
    path("sso/callback/", SsoCallbackView.as_view(), name="sso-callback"),
    path("sso/ticket/", SsoTicketView.as_view(), name="sso-ticket"),
    path("sso/logout/", SsoBackChannelLogoutView.as_view(), name="sso-logout"),
    path("password-reset/", PasswordResetRequestView.as_view(), name="password-reset"),
    path("set-password/", PasswordSetView.as_view(), name="set-password"),
    path("password/", PasswordChangeView.as_view(), name="password-change"),
]

urlpatterns = [
    path("api/health/", HealthView.as_view(), name="health"),
    path("api/instance/", InstanceView.as_view(), name="instance"),
    path("api/auth/", include((auth_patterns, "auth"))),
    path("api/reports/working-time/", ReportView.as_view(), name="working-time-report"),
    path("api/reports/payroll-summary/", PayrollSummaryView.as_view(), name="payroll-summary"),
    # Sin sesión y sin empresa en contexto: lo que autoriza es el enlace firmado,
    # y de él sale de quién es el registro. Ver `apps.reports.delivery`.
    path(
        "api/record-delivery/<str:uid>/<str:token>/",
        RecordDeliveryView.as_view(),
        name="record-delivery",
    ),
    path("api/overview/", OverviewView.as_view(), name="overview"),
    path("api/company/", CompanyView.as_view(), name="company"),
    # Art. 34.9, párrafo segundo: cómo se organizó el registro. Cuelga de
    # `company/` porque es de la empresa, no de una persona ni de un periodo.
    path(
        "api/company/record-arrangement/",
        RecordArrangementView.as_view(),
        name="record-arrangement",
    ),
    path("api/working-time-rules/", WorkingTimeRulesView.as_view(), name="working-time-rules"),
    path(
        "api/punches/delegated/",
        DelegatedPunchView.as_view(),
        name="punch-delegated",
    ),
    # Para aplicaciones que se integran, con credencial propia y su permiso.
    # Aparte del resto a propósito: quien llama aquí no es una persona, y la
    # forma de las respuestas la marca lo que un conector necesita, no lo que
    # una pantalla pinta.
    path("api/app/people/", ApplicationPeopleView.as_view(), name="app-people"),
    path(
        "api/app/people/<str:reference>/",
        ApplicationPersonView.as_view(),
        name="app-person",
    ),
    path("api/app/attendance/", ApplicationAttendanceView.as_view(), name="app-attendance"),
    path(
        "api/app/attendance/range/",
        ApplicationAttendanceRangeView.as_view(),
        name="app-attendance-range",
    ),
    path("api/app/me/", ApplicationMeView.as_view(), name="app-me"),
    path("api/app/absences/", ApplicationAbsencesView.as_view(), name="app-absences"),
    path("api/app/roster/", ApplicationRosterView.as_view(), name="app-roster"),
    path("api/app/calendar/", ApplicationCalendarView.as_view(), name="app-calendar"),
    path(
        "api/app/leave-types/",
        ApplicationLeaveTypesView.as_view(),
        name="app-leave-types",
    ),
    path(
        "api/app/availability/",
        ApplicationAvailabilityView.as_view(),
        name="app-availability",
    ),
    path("api/app/sessions/", ApplicationSessionView.as_view(), name="app-sessions"),
    path("api/overtime/", OvertimeView.as_view(), name="overtime"),
    path("api/missed-shifts/", MissedShiftView.as_view(), name="missed-shifts"),
    path(
        "api/missed-shifts/undo/",
        MissedShiftUndoView.as_view(),
        name="missed-shifts-undo",
    ),
    path(
        "api/holiday-recoveries/",
        HolidayRecoveryView.as_view(),
        name="holiday-recoveries",
    ),
    # La instalación, no una empresa: solo el superusuario de plataforma.
    # La ayuda de la aplicación. La lee cualquiera que haya entrado, incluida la
    # cuenta que administra la instalación: no son datos de una empresa.
    path("api/help/", HelpIndexView.as_view(), name="help-index"),
    path("api/help/search/", HelpSearchView.as_view(), name="help-search"),
    re_path(
        r"^api/help/articles/(?P<slug>[a-z0-9]+(?:[.\-][a-z0-9]+)*)/$",
        HelpArticleView.as_view(),
        name="help-article",
    ),
    path("api/platform/me/", WhoAmIView.as_view(), name="platform-me"),
    path("api/platform/audit/", PlatformAuditView.as_view(), name="platform-audit"),
    path("api/platform/admins/", PlatformAdminsView.as_view(), name="platform-admins"),
    path(
        "api/platform/admins/<uuid:admin_id>/",
        PlatformAdminView.as_view(),
        name="platform-admin",
    ),
    path(
        "api/platform/admins/<uuid:admin_id>/link/",
        PlatformAdminLinkView.as_view(),
        name="platform-admin-link",
    ),
    path(
        "api/platform/admins/<uuid:admin_id>/password/",
        PlatformAdminPasswordView.as_view(),
        name="platform-admin-password",
    ),
    path("api/platform/companies/", CompaniesView.as_view(), name="platform-companies"),
    path(
        "api/platform/companies/<uuid:company_id>/",
        PlatformCompanyView.as_view(),
        name="platform-company",
    ),
    path(
        "api/platform/companies/<uuid:company_id>/applications/",
        CompanyApplicationsView.as_view(),
        name="platform-company-applications",
    ),
    path(
        "api/platform/companies/<uuid:company_id>/applications/<uuid:application_id>/",
        CompanyApplicationView.as_view(),
        name="platform-company-application",
    ),
    path(
        "api/platform/companies/<uuid:company_id>/applications/<uuid:application_id>/credentials/",
        CompanyCredentialsView.as_view(),
        name="platform-company-credentials",
    ),
    path(
        "api/platform/companies/<uuid:company_id>/applications/<uuid:application_id>"
        "/credentials/<uuid:credential_id>/",
        CompanyCredentialView.as_view(),
        name="platform-company-credential",
    ),
    path(
        "api/platform/companies/<uuid:company_id>/admins/",
        CompanyAdminsView.as_view(),
        name="platform-company-admins",
    ),
    path(
        "api/platform/companies/<uuid:company_id>/admins/<uuid:person_id>/link/",
        CompanyAdminLinkView.as_view(),
        name="platform-company-admin-link",
    ),
    path(
        "api/platform/companies/<uuid:company_id>/support/",
        CompanySupportView.as_view(),
        name="platform-company-support",
    ),
    path(
        "api/platform/companies/<uuid:company_id>/identity/",
        CompanyIdentityView.as_view(),
        name="platform-company-identity",
    ),
    path("api/push/key/", PushKeyView.as_view(), name="push-key"),
    path("api/push/subscriptions/", PushSubscriptionView.as_view(), name="push-subscriptions"),
    path("api/push/devices/", NativePushDeviceView.as_view(), name="push-devices"),
    path("api/", include(router.urls)),
]

# El esquema y su visor. Configurable porque quien decide no somos nosotros:
# el producto es AGPL, así que el esquema no es un secreto --- está en el
# código --- pero es la instancia del cliente la que lo publica, y en un
# despliegue cerrado no hay razón para anunciar la superficie completa de la
# API a quien pase por delante.
#
# Por defecto se publica: es lo que hace utilizable una API, y quien
# autoaloja se beneficia de tenerlo a mano.
if settings.PUBLISH_API_SCHEMA:
    urlpatterns += [
        path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
        path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
    ]

if settings.DEBUG:
    urlpatterns += [path("admin/", admin.site.urls)]
