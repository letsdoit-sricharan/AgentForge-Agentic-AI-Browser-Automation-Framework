"""Add columns a newer version of a table has to an existing database.

The stores create their tables on first use; ``create_all`` never changes a
table that already exists. Until real migrations arrive, a column added to a
model (always nullable) is added here with ``ALTER TABLE ... ADD COLUMN``.
"""

from __future__ import annotations

from sqlalchemy import Table, inspect, text
from sqlalchemy.engine import Engine


def add_missing_columns(engine: Engine, table: Table) -> list[str]:
    """Add the nullable columns of ``table`` the database lacks; returns their names."""
    present = {c["name"] for c in inspect(engine).get_columns(table.name)}
    added = []
    with engine.begin() as conn:
        for column in table.columns:
            if column.name in present:
                continue
            if not column.nullable:
                raise RuntimeError(f"Cannot add NOT NULL column {table.name}.{column.name} in place.")
            kind = column.type.compile(dialect=engine.dialect)
            conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN "{column.name}" {kind}'))
            added.append(column.name)
    return added
