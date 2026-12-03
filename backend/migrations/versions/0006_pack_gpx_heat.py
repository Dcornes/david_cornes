"""gpx_days.heat: packed bytes instead of JSON (about a fifth the size)

The heat grid is most of a GPX day's row: [x, y, passes] per 10 m cell, often thousands of cells.
As JSON that's ~17 kB a day; packed (cells sorted, varint steps, zlib) it's ~3.5 kB. Same cells,
in the format of lift_vertical.gpx_days.pack_heat (copied here so this migration never changes).

Revision ID: 0006
Revises: 0005
Created: 2026-12-03
"""

import json
import zlib

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

FORMAT = 1


def pack(cells: list[list[int]]) -> bytes:
    out = bytearray()
    px = py = 0
    for x, y, n in sorted(cells):
        for v in (((x - px) << 1) ^ ((x - px) >> 63), ((y - py) << 1) ^ ((y - py) >> 63), n - 1):
            while v > 0x7F:
                out.append(v & 0x7F | 0x80)
                v >>= 7
            out.append(v)
        px, py = x, y
    return bytes([FORMAT]) + zlib.compress(bytes(out), 9)


def unpack(data: bytes) -> list[list[int]]:
    raw = zlib.decompress(data[1:])
    values, v, shift = [], 0, 0
    for byte in raw:
        v |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            values.append(v)
            v = shift = 0
    cells, px, py = [], 0, 0
    for i in range(0, len(values) - 2, 3):
        dx, dy, n = values[i:i + 3]
        px += (dx >> 1) ^ -(dx & 1)
        py += (dy >> 1) ^ -(dy & 1)
        cells.append([px, py, n + 1])
    return cells


def _convert(new_type, convert) -> None:
    connection = op.get_bind()
    op.add_column("gpx_days", sa.Column("heat_new", new_type, nullable=True))
    rows = connection.execute(sa.text("SELECT file_hash, heat FROM gpx_days WHERE heat IS NOT NULL")).fetchall()
    update = sa.text("UPDATE gpx_days SET heat_new = :heat WHERE file_hash = :key").bindparams(
        sa.bindparam("heat", type_=new_type))
    for key, heat in rows:
        connection.execute(update, {"key": key, "heat": convert(heat)})
    op.drop_column("gpx_days", "heat")
    op.alter_column("gpx_days", "heat_new", new_column_name="heat")


def upgrade() -> None:
    _convert(sa.LargeBinary(), pack)


def downgrade() -> None:
    _convert(JSONB(), lambda data: unpack(bytes(data)))
