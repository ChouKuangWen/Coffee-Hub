from sqlalchemy import Column, Integer, String, ForeignKey, DateTime, func, Computed, UniqueConstraint
from sqlalchemy.dialects.mysql import DATETIME
from app.models.base import Base


class OrderCancellation(Base):
    __tablename__ = "order_cancellations"
    cancellation_id = Column(Integer, primary_key=True, autoincrement=True)
    order_id = Column(Integer, ForeignKey("orders.order_id"), nullable=False, index=True)
    requested_by = Column(Integer, ForeignKey("users.user_id"), nullable=False)
    reason = Column(String(500), nullable=False)
    status = Column(String(20), nullable=False, default="pending", server_default="pending")
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    reviewed_by = Column(Integer, ForeignKey("users.user_id"), nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    review_note = Column(String(500), nullable=True)
    closed_by = Column(Integer, ForeignKey('users.user_id', ondelete='RESTRICT'), nullable=True)
    closed_at = Column(DATETIME(fsp=6), nullable=True)
    closure_reason = Column(String(500), nullable=True)
    pending_order_id = Column(Integer, Computed("CASE WHEN status = 'pending' THEN order_id ELSE NULL END", persisted=True))
    __table_args__ = (UniqueConstraint('pending_order_id', name='uq_cancellation_pending'),)
