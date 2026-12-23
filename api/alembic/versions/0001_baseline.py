"""baseline schema

Revision ID: 0001_baseline
Revises:
Create Date: 2026-01-01

The baseline is generated from the SQLAlchemy models so it can never drift from them; later
revisions should use `alembic revision --autogenerate`.
"""

from alembic import op

from app import models  # noqa: F401
from app.core.db import Base

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    Base.metadata.create_all(op.get_bind())


def downgrade() -> None:
    Base.metadata.drop_all(op.get_bind())
