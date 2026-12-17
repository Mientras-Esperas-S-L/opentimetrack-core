"""Un fichaje no se reescribe ni se borra, y lo impide la base de datos.

Lo mismo que el registro de actividad (`audit/0002`) y los avisos de turno
(`shifts/0004`). Hasta aquí solo lo prometía la aplicación: un fallo, una
consola o un `UPDATE` a mano cambiaban la hora de un fichaje sin que nada lo
impidiera. El sello lo **detecta** después, pero quien puede escribir en la
tabla puede recalcularlo (`Punch.compute_hash`); detectar no es impedir.

Tres cosas sí tienen que poder pasar, y son las únicas que se dejan:

- **Anular**: `is_active`, `voided_at` y `replaced_by` (`corrections.py`). Solo
  hacia la anulación: un fichaje anulado no vuelve a valer por la base.
- **Vaciar los datos de seguridad caducados**: `ip_address`, `device_id`,
  `user_agent` y `evidence` (`purge_security_metadata`). Solo a vacío: se pueden
  quitar, no reescribir.
- **Borrar lo que pasó los años de conservación** (`purge_expired_records`). La
  purga lo pide dentro de su transacción con `SET LOCAL ott.purga_fichajes =
  'on'`; sin eso, ningún `DELETE` pasa. `TRUNCATE`, nunca.

Lo demás se compara como fila entera menos esas columnas, a propósito: una
columna que se añada mañana queda protegida sin acordarse de nadie. Si tiene
que poder cambiar, que lo diga una migración.

No frena a quien administra la base: puede quitar el disparador. Para eso está
`/api/health/`, que responde 503 si falta o está apagado, y `ensure_append_only`,
que lo repone.
"""

from django.db import migrations

FORWARD = """
CREATE OR REPLACE FUNCTION punch_is_append_only() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'TRUNCATE' THEN
        RAISE EXCEPTION 'punches_punch is append-only: TRUNCATE is not allowed on this table';
    END IF;

    IF TG_OP = 'DELETE' THEN
        IF current_setting('ott.purga_fichajes', true) IS DISTINCT FROM 'on' THEN
            RAISE EXCEPTION 'punches_punch is append-only: DELETE is not allowed on this table'
                USING HINT = 'Void the clock event instead. Only the retention purge deletes.';
        END IF;
        RETURN OLD;
    END IF;

    IF (to_jsonb(NEW) - ARRAY['is_active', 'voided_at', 'replaced_by_id', 'ip_address',
                             'device_id', 'user_agent', 'evidence', 'updated_at'])
       IS DISTINCT FROM
       (to_jsonb(OLD) - ARRAY['is_active', 'voided_at', 'replaced_by_id', 'ip_address',
                             'device_id', 'user_agent', 'evidence', 'updated_at'])
    THEN
        RAISE EXCEPTION 'punches_punch: what a clock event records cannot be changed'
            USING HINT = 'Ask for a correction: it voids this event and records a new one.';
    END IF;

    IF NOT OLD.is_active AND (NEW.is_active OR NEW.voided_at IS DISTINCT FROM OLD.voided_at) THEN
        RAISE EXCEPTION 'punches_punch: a voided clock event stays voided';
    END IF;

    IF (NEW.ip_address IS DISTINCT FROM OLD.ip_address AND NEW.ip_address IS NOT NULL)
       OR (NEW.device_id IS DISTINCT FROM OLD.device_id AND NEW.device_id <> '')
       OR (NEW.user_agent IS DISTINCT FROM OLD.user_agent AND NEW.user_agent <> '')
       OR (NEW.evidence IS DISTINCT FROM OLD.evidence AND NEW.evidence <> '{}'::jsonb)
    THEN
        RAISE EXCEPTION 'punches_punch: security metadata can only be emptied';
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER punch_no_rewrite
    BEFORE UPDATE ON punches_punch
    FOR EACH ROW EXECUTE FUNCTION punch_is_append_only();

CREATE TRIGGER punch_no_delete
    BEFORE DELETE ON punches_punch
    FOR EACH ROW EXECUTE FUNCTION punch_is_append_only();

-- De sentencia, porque TRUNCATE no dispara los de fila.
CREATE TRIGGER punch_no_truncate
    BEFORE TRUNCATE ON punches_punch
    FOR EACH STATEMENT EXECUTE FUNCTION punch_is_append_only();
"""

BACKWARD = """
DROP TRIGGER IF EXISTS punch_no_truncate ON punches_punch;
DROP TRIGGER IF EXISTS punch_no_delete ON punches_punch;
DROP TRIGGER IF EXISTS punch_no_rewrite ON punches_punch;
DROP FUNCTION IF EXISTS punch_is_append_only();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("punches", "0016_aviso_turno_sin_fichar"),
    ]

    operations = [
        migrations.RunSQL(FORWARD, BACKWARD),
    ]
