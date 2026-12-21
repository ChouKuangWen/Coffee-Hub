from sqlalchemy import Column, BigInteger, Integer, String, ForeignKey, CheckConstraint, UniqueConstraint, Index
from sqlalchemy.dialects.mysql import DATETIME
from app.models.base import Base


class StockMovement(Base):
    __tablename__ = 'stock_movements'
    movement_id = Column(BigInteger, primary_key=True, autoincrement=True)
    order_id = Column(Integer, ForeignKey('orders.order_id', ondelete='RESTRICT'), nullable=False)
    order_item_id = Column(Integer, ForeignKey('order_items.order_item_id', ondelete='RESTRICT'), nullable=False)
    product_id = Column(Integer, ForeignKey('products.product_id', ondelete='RESTRICT'), nullable=False)
    kind = Column(String(10), nullable=False)
    quantity = Column(Integer, nullable=False)
    actor_id = Column(Integer, ForeignKey('users.user_id', ondelete='RESTRICT'), nullable=False)
    evidence_ref = Column(String(100), nullable=True)
    created_at = Column(DATETIME(fsp=6), nullable=False)
    __table_args__ = (
        UniqueConstraint('order_item_id', 'kind', name='uq_stock_item_kind'),
        Index('ix_stock_order_movement', 'order_id', 'movement_id'),
        CheckConstraint("kind IN ('DEDUCT','RETURN')", name='ck_stock_kind'),
        CheckConstraint('quantity > 0', name='ck_stock_quantity'),
    )
