# app/core/request_id_middleware.py
import uuid
from fastapi import Request

async def request_id_middleware(request: Request, call_next):
    """產生 request_id 並綁定整個請求的 Middleware。

    每個請求使用唯一 ID，讓系統、業務與審計紀錄可互相對照，並將 ID 回傳前端供追查。
    此 Middleware 須放在最外層。
    """

    #  產生唯一 request_id
    request_id = str(uuid.uuid4())

    #  綁定到 request.state
    request.state.request_id = request_id

    #  繼續往下執行（進入下一層 middleware / endpoint）
    response = await call_next(request)

    #  回傳給 client（方便前端 / tracing）
    response.headers["X-Request-ID"] = request_id

    return response