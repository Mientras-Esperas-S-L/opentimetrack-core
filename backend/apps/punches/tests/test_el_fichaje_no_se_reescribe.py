"""La base de datos no deja reescribir ni borrar un fichaje (migración `0017`).

Todo se prueba contra la base de verdad, con `UPDATE` y `DELETE` que no pasan
por el modelo: es lo que haría un fallo, una consola o alguien con `psql`, que
es justo de lo que esto protege. Cada intento va en su propio punto de
guardado para que el rechazo no se lleve por delante la transacción de la
prueba.
"""

from __future__ import annotations

from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from apps.common.models import tenant_context
from apps.punches.corrections import _void
from apps.punches.inmutable import borrado_de_fichajes
from apps.punches.models import Punch
from apps.punches.services import register_punch
from apps.punches.tests.a_mano import retocar_fichajes
from apps.tenants.models import Tenant
from apps.users.models import User


@pytest.fixture
def company(db):
    return Tenant.objects.create(name="ACME Ltd", tax_id="B11111111", time_zone="Europe/Madrid")


@pytest.fixture
def punch(company):
    with tenant_context(company.id):
        persona = User.objects.create_user(
            email="ana@example.com",
            password="a-sufficiently-long-password",
            tenant=company,
            first_name="Ana",
            last_name="García",
        )
        yield register_punch(
            employee=persona,
            company=company,
            ip_address="10.0.0.7",
            device_id="movil-ana",
            user_agent="Prueba/1.0",
        )


def sql(texto, *args):
    with connection.cursor() as cursor:
        cursor.execute(texto, list(args))


def rechazado(texto, *args) -> str:
    """Ejecuta y devuelve el mensaje con que la base se niega. Falla si no se niega."""
    with pytest.raises(DatabaseError) as error, transaction.atomic():
        sql(texto, *args)
    return str(error.value)


# ---------------------------------------------------------------- lo que no se deja


@pytest.mark.django_db
@pytest.mark.parametrize(
    "columna, valor",
    [
        ("timestamp", "2020-01-01T08:00:00Z"),
        ("punch_type", "OUT"),
        ("source", "ADMIN"),
        ("hours_nature", "OVERTIME"),
        ("hash_integrity", "0" * 64),
        ("time_zone", "Atlantic/Canary"),
    ],
)
def test_lo_que_el_fichaje_dice_no_se_cambia(punch, columna, valor):
    # La columna sale de la lista fija de arriba, no de fuera.
    orden = f"UPDATE punches_punch SET {columna} = %s WHERE id = %s"  # noqa: S608
    mensaje = rechazado(orden, valor, punch.pk)

    assert "cannot be changed" in mensaje
    punch.refresh_from_db()
    assert punch.verify_hash()


@pytest.mark.django_db
def test_no_se_borra(punch):
    assert "DELETE is not allowed" in rechazado("DELETE FROM punches_punch WHERE id = %s", punch.pk)
    assert Punch.objects_all_tenants.filter(pk=punch.pk).exists()


@pytest.mark.django_db
def test_no_se_vacia_la_tabla(punch):
    # Con las claves pendientes resueltas: si no, la base se negaría por eso y no
    # por el guardián, y la prueba no probaría nada.
    sql("SET CONSTRAINTS ALL IMMEDIATE")
    assert "TRUNCATE is not allowed" in rechazado("TRUNCATE punches_punch CASCADE")


@pytest.mark.django_db
def test_los_datos_de_seguridad_se_quitan_pero_no_se_reescriben(punch):
    assert "can only be emptied" in rechazado(
        "UPDATE punches_punch SET ip_address = '10.9.9.9' WHERE id = %s", punch.pk
    )
    assert "can only be emptied" in rechazado(
        "UPDATE punches_punch SET evidence = '{\"location\": 1}' WHERE id = %s", punch.pk
    )


# --------------------------------------------------------------- lo que sí se deja


@pytest.mark.django_db
def test_anular_se_puede_y_es_para_siempre(punch):
    with tenant_context(punch.tenant_id):
        _void(punch)
    punch.refresh_from_db()
    assert not punch.is_active and punch.voided_at is not None

    assert "stays voided" in rechazado(
        "UPDATE punches_punch SET is_active = true WHERE id = %s", punch.pk
    )
    assert "stays voided" in rechazado(
        "UPDATE punches_punch SET voided_at = now() WHERE id = %s", punch.pk
    )


@pytest.mark.django_db
def test_la_purga_de_datos_de_seguridad_pasa(punch):
    # Una escritura que no cambia nada tampoco molesta.
    sql("UPDATE punches_punch SET timestamp = timestamp WHERE id = %s", punch.pk)
    sql(
        "UPDATE punches_punch SET ip_address = NULL, device_id = '', user_agent = '', "
        "evidence = '{}' WHERE id = %s",
        punch.pk,
    )
    punch.refresh_from_db()
    assert punch.ip_address is None and punch.device_id == "" and punch.evidence == {}
    assert punch.verify_hash()


@pytest.mark.django_db
def test_borrar_solo_con_permiso_y_solo_dentro(punch):
    with borrado_de_fichajes():
        Punch.objects_all_tenants.filter(pk=punch.pk).delete()
    assert not Punch.objects_all_tenants.filter(pk=punch.pk).exists()

    # Fuera del bloque el permiso ya no vale, aunque siga la misma transacción.
    with tenant_context(punch.tenant_id):
        otro = register_punch(employee=punch.employee, company=punch.tenant)
    assert "DELETE is not allowed" in rechazado("DELETE FROM punches_punch WHERE id = %s", otro.pk)


@pytest.mark.django_db
def test_la_purga_de_los_anos_de_conservacion_borra(punch):
    hace_mucho = timezone.now() - timedelta(days=365 * 10)
    with retocar_fichajes():
        sql("UPDATE punches_punch SET timestamp = %s WHERE id = %s", hace_mucho, punch.pk)

    call_command("purge_expired_records", stdout=StringIO())

    assert not Punch.objects_all_tenants.filter(pk=punch.pk).exists()


# ------------------------------------------------------------------ que no se pierda


@pytest.mark.django_db
def test_sin_sus_guardianes_la_salud_lo_dice_y_el_comando_los_repone(client):
    sql("DROP TRIGGER IF EXISTS punch_no_delete ON punches_punch")
    try:
        respuesta = client.get("/api/health/")
    finally:
        call_command("ensure_append_only", stdout=StringIO())

    assert respuesta.status_code == 503
    assert "punch_no_delete" in respuesta.json()["checks"]["audit_append_only"]["detail"]
    assert client.get("/api/health/").status_code == 200
