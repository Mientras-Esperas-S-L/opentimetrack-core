"""Retocar fichajes por debajo de la aplicación, solo en pruebas.

La base no deja reescribir ni borrar un fichaje (migración `punches/0017`). Hay
pruebas que necesitan hacerlo igual: unas fabrican un pasado que la aplicación
nunca escribiría (un fichaje de hace media hora, uno de antes de que existiera
una columna), y otras simulan justo lo que el sello tiene que delatar, que es a
alguien con permisos de administrador tocando la tabla.

Las dos cosas pasan por aquí y se ven: quien escribe `retocar_fichajes()` está
haciendo lo que la base impide a todos los demás. Apagar el disparador es lo que
haría ese administrador, y en PostgreSQL `ALTER TABLE` va dentro de la
transacción de la prueba, así que se deshace con ella.
"""

from __future__ import annotations

from contextlib import contextmanager

from django.db import connection


@contextmanager
def retocar_fichajes():
    """`ALTER TABLE` no se deja hacer con comprobaciones de claves pendientes en
    la tabla, y las hay en cuanto la prueba ha fichado: Django crea las claves
    ajenas diferidas. Se resuelven antes y se vuelven a diferir después."""
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute("ALTER TABLE punches_punch DISABLE TRIGGER USER")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            cursor.execute("ALTER TABLE punches_punch ENABLE TRIGGER USER")
            cursor.execute("SET CONSTRAINTS ALL DEFERRED")
