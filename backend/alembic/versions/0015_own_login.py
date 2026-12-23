"""Own login: Google account on users, sessions, and baby photos.

Revision ID: 0015
Revises: 0014
"""
from alembic import op
import sqlalchemy as sa

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("google_sub", sa.String(), nullable=True))
    op.create_index("ix_users_google_sub", "users", ["google_sub"], unique=True)

    op.create_table(
        "auth_sessions",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("user_id", sa.String, nullable=False),
        sa.Column("expires_at", sa.DateTime, nullable=False),
        sa.Column("created_at", sa.DateTime, server_default=sa.func.now()),
    )
    op.create_index("ix_auth_sessions_id", "auth_sessions", ["id"])
    op.create_index("ix_auth_sessions_token_hash", "auth_sessions", ["token_hash"], unique=True)
    op.create_index("ix_auth_sessions_user_id", "auth_sessions", ["user_id"])

    op.create_table(
        "baby_photos",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("baby_id", sa.Integer, sa.ForeignKey("babies.id"), nullable=False),
        sa.Column("data", sa.LargeBinary, nullable=False),
        sa.Column("created_at", sa.DateTime, server_default=sa.func.now()),
    )
    op.create_index("ix_baby_photos_id", "baby_photos", ["id"])
    op.create_index("ix_baby_photos_key", "baby_photos", ["key"], unique=True)
    op.create_index("ix_baby_photos_baby_id", "baby_photos", ["baby_id"])

    # As in 0014: keep these off Supabase's public REST API
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TABLE auth_sessions ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE baby_photos ENABLE ROW LEVEL SECURITY")


def downgrade():
    op.drop_table("baby_photos")
    op.drop_table("auth_sessions")
    op.drop_index("ix_users_google_sub", table_name="users")
    op.drop_column("users", "google_sub")
