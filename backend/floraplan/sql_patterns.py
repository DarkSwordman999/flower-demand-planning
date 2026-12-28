"""Literal substring search for parameterized SQL LIKE/ILIKE."""


def literal_contains(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"
