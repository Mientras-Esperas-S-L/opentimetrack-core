"""The three doors of federated sign-in, and the one the provider knocks on.

`discover` answers «where do I sign in», `start` sends the browser to the provider and
`callback` brings it back with a session. `logout` is the other direction: the provider
telling us somebody's session must end.
"""

from __future__ import annotations

import logging
from urllib.parse import quote, urlparse

from django.conf import settings
from django.http import HttpResponseRedirect
from django.shortcuts import redirect
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.models import AuditAction
from apps.audit.services import record
from apps.common.exceptions import BusinessRuleError
from apps.common.models import set_current_tenant
from apps.tenants import sso
from apps.tenants.identity import SsoProvider

logger = logging.getLogger(__name__)


def redirect_uri(request) -> str:
    """Where the provider sends the browser back. Registered there, so it must match.

    From the settings, which derive it from PUBLIC_URL. Only without one, in
    development, from the request: behind a proxy the request carries the
    proxy's view of the scheme and host, which is not what was registered.
    `/api/instance/` publishes this same value, so whoever registers it does not
    have to guess.
    """
    configured = getattr(settings, "SSO_REDIRECT_URI", "") or ""
    return configured or request.build_absolute_uri("/api/auth/sso/callback/")


def _app_url() -> str:
    """La dirección por la que el sistema devuelve la entrada a la aplicación de
    Android. Un esquema propio (`SSO_APP_URL`), fijo en los ajustes: nunca sale de
    la petición, que es lo que impide usar esta vuelta para mandar a la gente a
    otro sitio.

    Que otra aplicación del móvil pudiera registrar el mismo esquema no le daría
    nada: el vale solo se canjea con el secreto que guardó la aplicación que
    empezó la entrada (`sso.take_ticket`).
    """
    return (getattr(settings, "SSO_APP_URL", "") or "").rstrip("/")


class _ToTheApp(HttpResponseRedirect):
    """Una redirección al esquema de la aplicación. Django solo deja http, https y
    ftp, y con razón; aquí se añade uno, y solo el de los ajustes."""

    def __init__(self, url: str):
        self.allowed_schemes = [*HttpResponseRedirect.allowed_schemes, urlparse(_app_url()).scheme]
        super().__init__(url)


def _back_to(request, app: bool, query: str):
    """La vuelta a quien empezó la entrada: la aplicación o la web, o None si no
    hay web configurada (una instalación que solo usa la API)."""
    if app and _app_url():
        return _ToTheApp(f"{_app_url()}?{query}")
    destino = _web_url(request)
    if not destino:
        return None
    path = "/entrando" if query.startswith("ticket=") else "/"
    return redirect(f"{destino}{path}?{query}")


def _web_url(request) -> str:
    """La aplicación web de esta instalación, sin barra final.

    Solo de los ajustes: sale de PUBLIC_URL y en producción nunca está vacía. Vacía,
    en desarrollo, la vuelta del proveedor contesta en JSON.
    """
    configurada = (getattr(settings, "SSO_WEB_URL", "") or "").rstrip("/")
    return configurada


class DiscoverSerializer(serializers.Serializer):
    email = serializers.EmailField()


class DiscoverAnswerSerializer(serializers.Serializer):
    sso = serializers.BooleanField(help_text="Whether that address signs in through a provider.")
    provider = serializers.CharField(required=False, help_text="Its display name, for the button.")
    slug = serializers.CharField(required=False)


@extend_schema(tags=["auth"])
class SsoDiscoverView(APIView):
    """Whether this address signs in here or at a provider."""

    permission_classes = [AllowAny]
    authentication_classes: list = []
    throttle_scope = "sso"

    @extend_schema(
        summary="Where does this address sign in",
        description=(
            "Answers from the email domain, so nobody has to know which of their employer's "
            "identity systems is theirs. It says nothing about whether the address exists."
        ),
        request=DiscoverSerializer,
        responses={200: DiscoverAnswerSerializer},
        auth=[],
    )
    def post(self, request):
        form = DiscoverSerializer(data=request.data)
        form.is_valid(raise_exception=True)

        provider = sso.provider_for_email(form.validated_data["email"])
        if provider is None:
            # Deliberately the same answer for «no provider» and «nobody with that
            # address»: otherwise this endpoint tells anyone who works here.
            return Response({"sso": False})
        return Response({"sso": True, "provider": provider.name, "slug": provider.slug})


@extend_schema(tags=["auth"])
class SsoStartView(APIView):
    """Sends the browser to the provider."""

    permission_classes = [AllowAny]
    authentication_classes: list = []
    throttle_scope = "sso"

    @extend_schema(
        summary="Start signing in at the provider",
        parameters=[],
        responses={302: None},
        auth=[],
    )
    def get(self, request, slug: str):
        # Igual que en el descubrimiento: la empresa sale del proveedor, no al revés.
        provider = SsoProvider.objects_all_tenants.filter(slug=slug, is_active=True).first()
        if provider is None or not provider.can_sign_people_in:
            raise BusinessRuleError(
                code="provider_unknown",
                message="No such identity provider.",
                details={"slug": slug},
            )

        # El secreto con el que la aplicación web ata esta entrada a su navegador
        # (ver `sso.take_ticket`). Obligatorio cuando la vuelta acaba en un vale, que
        # es cuando hay web: sin él, cualquiera podría empezar una entrada sin atar y
        # mandar su vale a otra persona. Quien llega sin él ---un enlace guardado, una
        # pestaña de antes--- vuelve a la pantalla de entrada, que lo genera.
        binding = request.query_params.get("binding", "")
        # Desde la aplicación de Android la entrada se abre en el navegador del
        # sistema, porque los proveedores no dejan entrar desde una vista web, y la
        # vuelta tiene que acabar otra vez en la aplicación.
        app = request.query_params.get("app") == "android" and bool(_app_url())
        if (app or _web_url(request)) and not sso.valid_binding(binding):
            return _back_to(request, app, "sso_error=start_from_sign_in")
        hint = request.query_params.get("hint", "")
        return redirect(sso.authorize_url(provider, redirect_uri(request), binding, hint, app))


class SessionAnswerSerializer(serializers.Serializer):
    access = serializers.CharField()
    refresh = serializers.CharField()
    created = serializers.BooleanField(help_text="Whether this sign-in created the person.")


@extend_schema(tags=["auth"])
class SsoCallbackView(APIView):
    """Where the provider sends the browser back, with a code."""

    permission_classes = [AllowAny]
    authentication_classes: list = []
    throttle_scope = "sso"

    @extend_schema(
        summary="Return from the provider",
        description=(
            "Exchanges the code, verifies the token, resolves the person and issues a session. "
            "The state is single use, so a replayed return is refused."
        ),
        responses={200: SessionAnswerSerializer},
        auth=[],
    )
    def get(self, request):
        """La vuelta del proveedor, con lo que salga bien o mal.

        Lo que falla aquí lo lee **una persona en su navegador**, no una
        integración: un JSON de la API en pantalla ---«person_not_here», con su
        traza y su cabecera--- no le dice nada a quien solo quería fichar. Así que
        el rechazo se devuelve a la pantalla de entrada con el motivo, igual que el
        acierto se devuelve con el vale. Sin aplicación web configurada se responde
        como antes, que es lo que esperan las instalaciones que solo usan la API.
        """
        app = sso.state_is_for_app(request.query_params.get("state", ""))
        try:
            return self._volver(request, app)
        except BusinessRuleError as refusal:
            back = _back_to(request, app, f"sso_error={quote(refusal.code)}")
            if back is None:
                raise
            logger.info("sso: sign-in refused (%s)", refusal.code)
            return back

    def _volver(self, request, app: bool):
        from apps.users.serializers import issue_tokens

        error = request.query_params.get("error")
        if error:
            # The provider refused. Its own message is not ours to relay verbatim.
            logger.info("sso: provider refused the sign-in: %s", error)
            raise BusinessRuleError(
                code="provider_refused",
                message="The identity provider did not authorise the sign-in.",
                details={"error": error[:100]},
            )

        kept = sso.take_state(request.query_params.get("state", ""))
        provider = SsoProvider.objects_all_tenants.filter(
            pk=kept["provider"], is_active=True
        ).first()
        if provider is None:
            raise BusinessRuleError(code="provider_unknown", message="No such identity provider.")

        tokens = sso.exchange_code(
            provider, request.query_params.get("code", ""), kept["verifier"], kept["redirect_uri"]
        )
        claims = sso.validated_claims(provider, tokens["id_token"], kept["nonce"])
        # Antes de buscar a nadie: si vuelve otra cuenta, no se ancla ni se crea nada.
        if sso.other_account(provider, claims, kept.get("hint", "")):
            raise BusinessRuleError(
                code="other_account",
                message="The provider signed in a different account from the one typed.",
            )

        set_current_tenant(provider.tenant_id)
        person, created = sso.resolve_person(provider, claims)
        if not person.is_active:
            raise BusinessRuleError(
                code="person_inactive", message="That account is not active here."
            )
        # La empresa, también. Sin esto el proveedor abría sesión a la gente de
        # una empresa desactivada; la sesión moría en la primera petición, pero
        # contestar «adelante» a quien no puede entrar es mentirle.
        if not provider.tenant.is_active:
            raise BusinessRuleError(
                code="company_inactive", message="This company has been deactivated."
            )

        sesion = {**issue_tokens(person), "created": created}

        # Quien está al otro lado de esta llamada es **el navegador de una persona**,
        # que llega aquí por una redirección del proveedor y espera acabar dentro de
        # la aplicación, no mirando un JSON. Así que se le devuelve a la aplicación
        # web con un vale de un solo uso, y ella lo canjea por la sesión.
        #
        # Los testigos no viajan en esa redirección a propósito: quedarían en el
        # historial, en el registro del servidor web y en el `Referer` de la primera
        # imagen que cargara la página.
        if (app and _app_url()) or _web_url(request):
            ticket = sso.leave_ticket(sesion, kept.get("binding", ""))
            return _back_to(request, app, f"ticket={ticket}")

        # Sin aplicación web configurada ---una instalación que solo use la API---
        # se responde como antes, que es lo que esperan sus integraciones.
        return Response(sesion, status=status.HTTP_200_OK)


class TicketSerializer(serializers.Serializer):
    ticket = serializers.CharField()
    proof = serializers.CharField(
        help_text="The secret the web app kept when it started this sign-in, in this browser."
    )


@extend_schema(tags=["auth"])
class SsoTicketView(APIView):
    """La aplicación web recoge aquí la sesión que dejó el proveedor.

    El último paso del viaje: el navegador vuelve del proveedor a la API, la API lo
    devuelve a la aplicación web con un vale, y la aplicación lo cambia por la sesión.
    El vale no sirve para nada más, se canjea **una vez**, caduca en un minuto y solo
    lo recoge el navegador que empezó la entrada, que lo demuestra con su secreto.
    """

    permission_classes = [AllowAny]
    authentication_classes: list = []
    throttle_scope = "sso"

    @extend_schema(
        summary="Collect the session left by the provider",
        request=TicketSerializer,
        responses={200: SessionAnswerSerializer},
        auth=[],
    )
    def post(self, request):
        form = TicketSerializer(data=request.data)
        form.is_valid(raise_exception=True)
        return Response(
            sso.take_ticket(form.validated_data["ticket"], form.validated_data["proof"])
        )


class LogoutTokenSerializer(serializers.Serializer):
    logout_token = serializers.CharField()


@extend_schema(tags=["auth"])
class SsoBackChannelLogoutView(APIView):
    """The provider telling us to end somebody's session.

    Without this, changing a password at the provider because it was stolen leaves the
    session here alive for as long as its refresh lasts. Deactivating somebody is
    already covered from the other side; this covers the compromise.
    """

    permission_classes = [AllowAny]
    authentication_classes: list = []

    @extend_schema(
        summary="End a session on the provider's word",
        description="OIDC Back-Channel Logout: a signed logout_token naming the subject.",
        request=LogoutTokenSerializer,
        responses={200: None},
        auth=[],
    )
    def post(self, request):
        import jwt

        form = LogoutTokenSerializer(data=request.data)
        form.is_valid(raise_exception=True)
        token = form.validated_data["logout_token"]

        try:
            unverified = jwt.decode(token, options={"verify_signature": False})
        except jwt.PyJWTError as exc:
            raise BusinessRuleError(
                code="logout_token_malformed", message="Unreadable logout token."
            ) from exc

        provider = SsoProvider.objects_all_tenants.filter(
            issuer=unverified.get("iss", ""), is_active=True
        ).first()
        if provider is None:
            raise BusinessRuleError(code="issuer_not_trusted", message="Unknown issuer.")

        claims = sso.validated_claims(provider, token, nonce="")
        if "sub" not in claims:
            raise BusinessRuleError(
                code="logout_token_incomplete", message="No subject to sign out."
            )

        set_current_tenant(provider.tenant_id)
        person, ended = _end_sessions_of(provider, claims["sub"])
        if ended:
            # Que las sesiones de alguien se acaben porque lo dice un proveedor es de
            # las cosas que hay que poder responder después: quién lo dijo, de quién y
            # cuántas. El `record()` va aquí, donde ocurre, y no en una función aparte.
            record(
                action=AuditAction.SESSIONS_ENDED,
                actor=None,
                actor_label=f"proveedor · {provider.name}",
                company=provider.tenant,
                target=person,
                target_type="user",
                target_label=(person.get_full_name() or person.email) if person else claims["sub"],
                changes={"issuer": provider.issuer, "sessions_ended": ended},
            )
        return Response({"sessions_ended": ended})


def _end_sessions_of(provider: SsoProvider, subject: str):
    """Blacklists every outstanding refresh token of that person.

    The access token still lives out its fifteen minutes: revoking those would mean
    checking a list on every request, which is the cost this design chose not to pay.
    Fifteen minutes is the window, and it is stated rather than hidden.
    """
    from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken

    from apps.users.models import User

    person = User.objects.filter(tenant=provider.tenant, oidc_sub=subject).first()
    if person is None:
        return None, 0
    # Two queries whatever the number of tokens: the ones still open, then all of them
    # into the blacklist at once. Tokens already blacklisted do not count as ended now.
    still_open = list(
        OutstandingToken.objects.filter(user=person, blacklistedtoken__isnull=True).values_list(
            "id", flat=True
        )
    )
    BlacklistedToken.objects.bulk_create(
        [BlacklistedToken(token_id=token_id) for token_id in still_open], ignore_conflicts=True
    )
    return person, len(still_open)
