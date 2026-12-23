"""Add watch_devices table for smartwatch pairing.

Revision ID: 0014
Revises: 0013
"""
from alembic import op
import sqlalchemy as sa

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "watch_devices",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("code", sa.String(6), nullable=True),
        sa.Column("code_expires_at", sa.DateTime, nullable=False),
        sa.Column("user_id", sa.String, nullable=True),
        sa.Column("user_email", sa.String, nullable=True),
        sa.Column("baby_id", sa.Integer, sa.ForeignKey("babies.id"), nullable=True),
        sa.Column("linked_at", sa.DateTime, nullable=True),
        sa.Column("created_at", sa.DateTime, server_default=sa.func.now()),
    )
    op.create_index("ix_watch_devices_id", "watch_devices", ["id"])
    op.create_index("ix_watch_devices_token_hash", "watch_devices", ["token_hash"], unique=True)
    op.create_index("ix_watch_devices_code", "watch_devices", ["code"], unique=True)
    op.create_index("ix_watch_devices_user_id", "watch_devices", ["user_id"])
    op.create_index("ix_watch_devices_baby_id", "watch_devices", ["baby_id"])

    # Supabase serves public tables over its own REST API. With RLS on and no
    # policies, only the table owner (this backend) can read pairing codes.
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TABLE watch_devices ENABLE ROW LEVEL SECURITY")


def downgrade():
    op.drop_table("watch_devices")
