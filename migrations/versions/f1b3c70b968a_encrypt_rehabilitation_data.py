"""Encrypt rehabilitation goals, appointment titles and progress metrics."""

import json

import sqlalchemy as sa
from alembic import context, op
from cryptography.fernet import Fernet
from flask import current_app


revision = "f1b3c70b968a"
down_revision = "2a5051c8b3f7"
branch_labels = None
depends_on = None

BATCH_SIZE = 500


def _setup():
    if context.is_offline_mode():
        raise RuntimeError("Run this data migration with an online database connection.")
    key = current_app.config.get("FERNET_KEY")
    if not key:
        raise RuntimeError("Set FERNET_KEY before migrating rehabilitation data.")
    cipher = Fernet(key.encode("ascii"))
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        connection.execute(sa.text(
            "LOCK TABLE rehab_plans, plan_items, progress_records IN ACCESS EXCLUSIVE MODE"
        ))
    return connection, cipher


def _rewrite(connection, tablename, source, source_type, target, target_type, transform):
    columns = [sa.column("id", sa.Integer()), sa.column(source, source_type)]
    if target != source:
        columns.append(sa.column(target, target_type))
    table = sa.table(tablename, *columns)
    read = sa.select(table.c.id, table.c[source]).order_by(table.c.id).limit(BATCH_SIZE)
    write = table.update().where(table.c.id == sa.bindparam("row_id")).values({
        target: sa.bindparam("new_value", type_=target_type),
    })
    rows = connection.execute(read).all()
    while rows:
        connection.execute(write, [
            {"row_id": row_id, "new_value": transform(value)} for row_id, value in rows
        ])
        rows = connection.execute(read.where(table.c.id > rows[-1][0])).all()


def _swap_metrics(old_type, new_type, connection, transform):
    op.add_column("progress_records", sa.Column("metrics_migrated", new_type, nullable=True))
    _rewrite(connection, "progress_records", "metrics", old_type,
             "metrics_migrated", new_type, transform)
    with op.batch_alter_table("progress_records") as batch:
        batch.drop_column("metrics")
        batch.alter_column("metrics_migrated", new_column_name="metrics",
                           existing_type=new_type, nullable=False)


def upgrade():
    connection, cipher = _setup()

    def encrypt(value):
        return cipher.encrypt(value.encode("utf-8")).decode("ascii")

    with op.batch_alter_table("plan_items") as batch:
        batch.alter_column("title", existing_type=sa.String(255), type_=sa.Text(), existing_nullable=False)

    _rewrite(connection, "rehab_plans", "goal", sa.Text(), "goal", sa.Text(), encrypt)
    _rewrite(connection, "plan_items", "title", sa.Text(), "title", sa.Text(), encrypt)
    _swap_metrics(sa.JSON(), sa.Text(), connection,
                  lambda value: encrypt(json.dumps(value, ensure_ascii=False)))


def downgrade():
    connection, cipher = _setup()

    def decrypt(value):
        return cipher.decrypt(value.encode("ascii")).decode("utf-8")

    def restore_title(value):
        title = decrypt(value)
        if len(title) > 255:
            raise RuntimeError("An appointment title exceeds the previous 255-character limit.")
        return title

    _rewrite(connection, "rehab_plans", "goal", sa.Text(), "goal", sa.Text(), decrypt)
    _rewrite(connection, "plan_items", "title", sa.Text(), "title", sa.Text(), restore_title)
    _swap_metrics(sa.Text(), sa.JSON(), connection, lambda value: json.loads(decrypt(value)))

    with op.batch_alter_table("plan_items") as batch:
        batch.alter_column("title", existing_type=sa.Text(), type_=sa.String(255), existing_nullable=False)
