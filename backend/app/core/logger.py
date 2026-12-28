# app/core/logger.py
import logging
import sys
import json

# 將紀錄統一整理為 JSON，方便 ELK 或 GCP 日誌服務解析。
class JsonFormatter(logging.Formatter):
    def format(self, record):
        """將日誌紀錄整理為結構化 JSON，供 ELK 或 Cloud Logging 解析，並依 request_id 等欄位查詢。"""

        log_record = {
            "time": self.formatTime(record),     # 時間
            "level": record.levelname,           # 記錄層級：INFO 或 ERROR。
            "logger": record.name,               # logger 名稱（app.system / app.biz）
            "message": record.msg,               # 原始訊息
        }

        # 若訊息本身是 dict，就將欄位合併到這筆 JSON 紀錄。
        if isinstance(record.msg, dict):
            log_record.update(record.msg)

        return json.dumps(log_record, ensure_ascii=False)


def setup_app_logging():
    """初始化應用程式的日誌設定。

    為 app、app.system、app.biz 與 app.audit 設定 JSON 輸出，不修改 Uvicorn 本身的記錄器。
    """

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())

    # 建立多個 logger（分層）
    for name in ["app", "app.system", "app.biz", "app.audit"]:
        logger = logging.getLogger(name)
        logger.setLevel(logging.INFO)

        # 清空舊 handler（避免重複輸出）
        logger.handlers = []

        logger.addHandler(handler)

        # 關閉向上傳遞（避免重複 log 到 root logger）
        logger.propagate = False


# 提供給其他模組直接 import 使用
system_logger = logging.getLogger("app.system")   # 系統流程（middleware）
business_logger = logging.getLogger("app.biz")    # 業務行為（訂單/商品）
audit_logger = logging.getLogger("app.audit")     # 審計紀錄（準備寫 DB）
