"""What is still readable after deleting for good: every text and JSON column of the database."""
from psycopg import sql

from database import connection


def leftovers(*words):
    """`table.column` of each column in which one of the words still stands."""
    found = set()
    with connection() as db:
        columns = db.execute(
            """SELECT table_name,column_name FROM information_schema.columns JOIN information_schema.tables
               USING(table_schema,table_name) WHERE table_schema='public' AND table_type='BASE TABLE'
               AND data_type IN ('text','character varying','json','jsonb','ARRAY')""").fetchall()
        for row in columns:
            table, column = row["table_name"], row["column_name"]
            query = sql.SQL("SELECT EXISTS(SELECT 1 FROM {} WHERE {}::text ILIKE ANY(%s)) e").format(
                sql.Identifier(table), sql.Identifier(column))
            if db.execute(query, ([f"%{word}%" for word in words],)).fetchone()["e"]:
                found.add(f"{table}.{column}")
    return found

