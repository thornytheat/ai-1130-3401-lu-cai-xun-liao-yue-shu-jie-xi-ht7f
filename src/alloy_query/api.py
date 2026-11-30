from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, JsonValue

from .comparison import compare
from .cut_plan import service as cut_plan
from .documents import PLAN_SCENARIOS, DocumentError, read_scenario
from .receipt import verify
from .workflow import STAGES, WorkflowError, prepare, probe, run

app = FastAPI(title="铝材询料约束解析", version="1.0.0")


class Amendment(BaseModel):
    original: dict[str, JsonValue]
    amendment: dict[str, JsonValue]


@app.exception_handler(WorkflowError)
async def report_error(_, error):
    return JSONResponse(
        status_code=404 if error.code == "UNKNOWN_STAGE" else 422,
        content={"detail": error.payload},
    )


@app.get("/healthz")
def health():
    return {"status": "ready", "version": app.version}


@app.get("/api/scenarios/{name}")
def scenario(name: Literal["regular", "exception"]):
    return {"case": name, "values": read_scenario(name)}


@app.exception_handler(DocumentError)
async def unavailable_sample(_, error):
    return JSONResponse({"detail": str(error)}, status_code=503)


@app.get("/api/demo/{name}")
def demo(name: Literal["regular", "exception"]):
    return run(read_scenario(name), summary=True)


app.post("/api/run")(run)


@app.get("/api/cut_plan/scenarios/{name}")
def cut_plan_scenario(name: Literal["regular", "amendment"]):
    return {"case": name, "values": read_scenario(name, PLAN_SCENARIOS)}


@app.post("/api/cut_plan/plan")
def plan_cuts(document: dict[str, JsonValue]):
    return prepare(document)


@app.post("/api/cut_plan/inspect")
def inspect_cut_plan(document: dict[str, JsonValue]):
    try:
        return cut_plan.inspect(document)
    except ValueError as error:
        raise WorkflowError(
            "STAGE_INPUT_REJECTED", cut_plan.STAGE, getattr(error, "fields", [])
        ) from error


@app.get("/api/cut_plan/schema")
def cut_plan_schema():
    return cut_plan.schema()


@app.post("/api/compare")
def compare_documents(document: Amendment):
    return compare(document.original, document.amendment)


@app.post("/api/verify")
def check_receipt(document: dict[str, dict[str, JsonValue]]):
    try:
        return verify(document.get("receipt", {}), document.get("source"))
    except (KeyError, ValueError, TypeError) as error:
        raise HTTPException(422, "决策单格式错误") from error


def read_stage(name):
    def inspect(document: dict[str, dict[str, JsonValue] | None]):
        return probe(name, document.get("values"))

    return inspect


for stage, service in STAGES.items():
    app.add_api_route(
        f"/api/{stage}/schema", service.schema, methods=["GET"], tags=[stage]
    )
    app.add_api_route(
        f"/api/{stage}/inspect", read_stage(stage), methods=["POST"], tags=[stage]
    )
