"""Isolated preview webhook HTTP adapter. Never expose without TLS and scope controls."""
from fastapi import FastAPI, HTTPException, Request
from .services.edge_admission import admission_review
import json,os
app=FastAPI(title='CarbonFlow Admission Preview',docs_url=None,redoc_url=None,openapi_url=None)
@app.post('/admission')
async def admission(request:Request):
    body=bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body)>262144: raise HTTPException(413,'AdmissionReview too large')
    try: return admission_review(json.loads(body),live_annotation=os.getenv('CARBONFLOW_EDGE_WEBHOOK_MODE')=='scoped-annotation')
    except (ValueError,TypeError,AttributeError,KeyError) as exc: raise HTTPException(422,'Malformed AdmissionReview') from exc
