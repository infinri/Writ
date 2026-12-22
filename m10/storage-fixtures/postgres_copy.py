"""PostgreSQL binary COPY representation of exact Writ SQLite source columns."""

from struct import pack

HEADER = b"PGCOPY\n\xff\r\n\0" + pack("!II", 0, 0)
TRAILER = pack("!h", -1)
TYPES = {"INTEGER": "bigint", "TEXT": "text", "BLOB": "bytea"}


class ConversionError(ValueError):
    """A source field has no lossless representation in its declared target column."""


def column_types(table, columns):
    if table == "sqlite_sequence":  # SQLite's internal table has no declared affinities.
        if [col[1] for col in columns] != ["name", "seq"]:
            raise ConversionError("unsupported SQLite sequence schema")
        return ["text", "bigint"]
    try:
        return [TYPES[col[2]] for col in columns]
    except KeyError:
        raise ConversionError("unsupported SQLite column type") from None


def binary_field(kind, value):
    if kind == "bigint" and type(value) is int:
        return pack("!q", value)
    if kind == "bytea" and type(value) is bytes:
        return value
    if kind == "text" and type(value) is str and "\0" not in value:
        return value.encode("utf-8")
    raise ConversionError("source value cannot be represented in its PostgreSQL column")


def write_row(kinds, row, write):
    write(pack("!h", len(kinds)))
    for kind, value in zip(kinds, row, strict=True):
        if value is None:
            write(pack("!i", -1))
        else:
            field = binary_field(kind, value)
            write(pack("!i", len(field)))
            write(field)
