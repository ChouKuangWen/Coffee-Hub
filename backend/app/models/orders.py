from sqlalchemy import Column, Integer, String, DECIMAL, ForeignKey, DateTime, UniqueConstraint, Boolean, Index
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from app.models.base import Base  # 從 base.py 匯入 Base，作為 ORM 基底類別

class Orders(Base):
    __tablename__ = "orders"  #對應資料表名稱
    order_id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.user_id"), nullable=True, index=True, comment="下單會員 ID")
    status = Column(String(50), nullable=False, default="待付款", index=True, comment="訂單狀態")
    total = Column(DECIMAL(10,2), nullable=False, comment="總金額")
    checkout_key = Column(String(36), nullable=True)
    checkout_fingerprint = Column(String(64), nullable=True)
    checkout_fingerprint_version = Column(String(40), nullable=True)
    seller_id = Column(Integer, ForeignKey('users.user_id', ondelete='RESTRICT'), nullable=True)
    buyer_username = Column(String(50), nullable=True)
    recipient_name = Column(String(50), nullable=True)
    recipient_phone = Column(String(20), nullable=True)
    recipient_address = Column(String(255), nullable=True)
    terminal_at = Column(DATETIME(fsp=6), nullable=True)
    recipient_cleared_at = Column(DATETIME(fsp=6), nullable=True)
    recipient_hold = Column(Boolean, nullable=False, default=False, server_default='0')
    recipient_hold_ref = Column(String(100), nullable=True)
    stock_deducted = Column(Boolean, nullable=False, default=False, server_default="0")
    stock_returned_at = Column(DateTime, nullable=True)
    __table_args__ = (UniqueConstraint('user_id', 'checkout_key', name='uq_orders_checkout'),
        Index('ix_orders_seller_created', 'seller_id', 'created_at', 'order_id'),
        Index('ix_orders_buyer_created', 'user_id', 'created_at', 'order_id'),
        Index('ix_orders_recipient_terminal', 'status', 'terminal_at', 'recipient_cleared_at'))
    created_at = Column(DateTime, default=func.now(), index=True, comment="建立時間")
    status_updated_at = Column(DateTime, default=func.now(), onupdate=func.now(), comment="狀態變動時間")
    user = relationship("Users", back_populates="order", foreign_keys=[user_id])
    order_items = relationship("OrderItems", back_populates="order", cascade="all, delete-orphan")
