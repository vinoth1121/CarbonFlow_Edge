"""Local synthetic-only demo. Do not deploy as a public service."""
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse,RedirectResponse
from .api.routes.edge_intelligence import router
app=FastAPI(title='CarbonFlow Edge offline preview',docs_url=None,redoc_url=None,openapi_url=None)
@app.middleware('http')
async def local_preview(request:Request,call_next):
    if request.headers.get('host') not in ('localhost:8005','127.0.0.1:8005'):
        return JSONResponse({'detail':'Local host required'},status_code=403)
    if request.method=='POST' and request.headers.get('origin') not in ('http://localhost:8005','http://127.0.0.1:8005'):
        return JSONResponse({'detail':'Local origin required'},status_code=403)
    if request.url.path.endswith('/host'):
        return JSONResponse({'source':'offline_simulation','note':'Real host telemetry is available only in the authenticated full application or the local hardware probe.','battery':None,'cpu_topology':None,'idle_states':None,'rapl':None})
    if request.method=='POST':
        try:
            size=int(request.headers.get('content-length','0'))
            if not 0<size<=65536:raise ValueError
        except ValueError:return JSONResponse({'detail':'Invalid or excessive request length'},status_code=413)
    response=await call_next(request);response.headers['Cache-Control']='no-store';response.headers['X-Content-Type-Options']='nosniff';return response
app.include_router(router,prefix='/api/v1')
@app.get('/')
@app.get('/api/v1/research/control-centre')
def root():return RedirectResponse('/api/v1/research/edge')
