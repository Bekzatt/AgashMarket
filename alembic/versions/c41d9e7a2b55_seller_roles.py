"""Seller: роль (admin/seller) и «отключён»

Revision ID: c41d9e7a2b55
Revises: a3e5b8c21f07
Create Date: 2026-12-06 10:00:00

"""
from alembic import op
import sqlalchemy as sa

revision = 'c41d9e7a2b55'
down_revision = 'a3e5b8c21f07'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('sellers', sa.Column('role', sa.String(20), nullable=True))
    op.add_column('sellers', sa.Column('isActive', sa.Boolean(), nullable=True))
    sellers = sa.table('sellers', sa.column('role', sa.String()), sa.column('isActive', sa.Boolean()),
                       sa.column('ФИО', sa.Unicode()))
    # все существующие — продавцы, пользователь с логином admin — администратор.
    # Если такого нет, касса при запуске предложит создать администратора.
    op.execute(sellers.update().values(role='seller', isActive=True))
    op.execute(sellers.update().where(sellers.c['ФИО'] == 'admin').values(role='admin'))


def downgrade() -> None:
    op.drop_column('sellers', 'isActive')
    op.drop_column('sellers', 'role')
