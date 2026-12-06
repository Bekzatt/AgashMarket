"""Аралас: сколько из суммы оплачено Kaspi (остальное — наличными)

Revision ID: e5a7c3d91b20
Revises: c41d9e7a2b55
Create Date: 2026-12-06 12:00:00

"""
from alembic import op
import sqlalchemy as sa

revision = 'e5a7c3d91b20'
down_revision = 'c41d9e7a2b55'
branch_labels = None
depends_on = None

TABLES = ('carts', 'orders', 'debts')


def upgrade() -> None:
    # старые «Аралас» остаются без разбивки (NULL) — в отчёте они показываются отдельной строкой
    for table in TABLES:
        op.add_column(table, sa.Column('Сумма Kaspi', sa.Integer(), nullable=True))


def downgrade() -> None:
    for table in TABLES:
        op.drop_column(table, 'Сумма Kaspi')
