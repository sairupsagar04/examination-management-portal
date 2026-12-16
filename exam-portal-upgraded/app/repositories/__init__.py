"""Repository layer: the only place raw SQL lives.

Every function takes an open sqlite3 connection as its first argument so
services can compose several repository calls inside one transaction.
All queries are parameterised (no string-built SQL with user input), and
rows are returned as plain dicts so upper layers never depend on sqlite3.Row.
"""


def row_to_dict(row):
    return dict(row) if row is not None else None


def rows_to_dicts(rows):
    return [dict(r) for r in rows]
