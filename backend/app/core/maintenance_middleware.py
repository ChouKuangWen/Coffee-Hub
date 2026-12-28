"""Pure ASGI lease: includes streaming responses and background task completion."""
from starlette.responses import JSONResponse
from app.services import maintenance_service as maintenance
from contextlib import asynccontextmanager


@asynccontextmanager
async def request_admission(scope):
    from app.models.base import get_db
    provider = scope['app'].dependency_overrides.get(get_db, get_db)
    async for db in provider():
        async with maintenance.admission(db):
            yield
            return
    raise maintenance.MaintenanceUnavailable('MAINTENANCE_MODE')


class MaintenanceMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope['path'] in ('/', '/health', '/health/ready') or scope['method'] == 'OPTIONS':
            return await self.app(scope, receive, send)
        try:
            async with request_admission(scope):
                return await self.app(scope, receive, send)
        except maintenance.MaintenanceUnavailable:
            response = JSONResponse(status_code=503, content={'detail':'系統維護中，請稍後再試',
                'code':'MAINTENANCE_MODE','request_id':scope.get('state',{}).get('request_id')},
                headers={'Cache-Control':'no-store','Retry-After':'30'})
            await response(scope, receive, send)
