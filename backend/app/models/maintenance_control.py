"""資料庫持久保存維護閘門，並使用另一筆 InnoDB 資料列協調共用鎖與排他鎖。"""
from sqlalchemy import Column, Integer, BigInteger, String, DateTime, event, DDL
from app.models.base import Base


class MaintenanceControl(Base):
    __tablename__ = 'maintenance_control'
    id = Column(Integer, primary_key=True)
    state = Column(String(30), nullable=False)
    owner = Column(String(36), nullable=True)
    updated_at = Column(DateTime, nullable=True)
    __table_args__ = {'mysql_engine': 'InnoDB'}


event.listen(MaintenanceControl.__table__, 'after_create', DDL(
    "INSERT INTO maintenance_control(id,state) VALUES(1,'normal'),(2,'barrier')"))


class MaintenanceOperation(Base):
    """持久保存已通行的操作；失去鎖不代表操作已完成。"""
    __tablename__ = 'maintenance_operations'
    operation_id = Column(String(36), primary_key=True)
    lease_connection_id = Column(BigInteger, nullable=False)
    created_at = Column(DateTime, nullable=False)
    worker_host = Column(String(255), nullable=True)
    worker_pid = Column(Integer, nullable=True)
    __table_args__ = {'mysql_engine': 'InnoDB'}
