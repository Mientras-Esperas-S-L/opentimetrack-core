"""La única puerta para borrar fichajes.

La base rechaza cualquier `DELETE` sobre `punches_punch` (migración `0017`)
salvo que la transacción lo pida. Pedirlo es esto, y a propósito tiene un
nombre que se busca: quien lo escriba está borrando el registro de jornada, y
eso solo lo hace la purga de los años de conservación (y la semilla de
demostración, que rehace una empresa de mentira).
"""

from __future__ import annotations

from contextlib import contextmanager

from django.db import connection, transaction


@contextmanager
def borrado_de_fichajes():
    """Deja borrar fichajes dentro del bloque, y solo dentro.

    `SET LOCAL` dura hasta el final de la transacción **más externa**, así que
    dentro de otra transacción el permiso seguiría vivo al salir del bloque. Por
    eso se apaga a la salida, con éxito o sin él.
    """
    with transaction.atomic():
        if connection.vendor != "postgresql":
            yield
            return
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL ott.purga_fichajes = 'on'")
        try:
            yield
        finally:
            if not connection.needs_rollback:
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL ott.purga_fichajes = 'off'")
