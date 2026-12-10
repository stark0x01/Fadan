from pathlib import Path

from fastapi import FastAPI, File, Form, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from agent import diagnose_leaf_with_context, run_fadan_agent

app = FastAPI(title="FADAN Autonomous Agronomist API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class AgentRequest(BaseModel):
    farmer_id: str = "farmer_1"
    message: str | None = None
    simulate_crisis: str = "none"


def _error(exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=500, content={"status": "error", "detail": f"{type(exc).__name__}: {exc}"})


@app.get("/")
def health_check():
    return {"status": "FADAN Agent is online"}


@app.post("/api/agent")
def api_agent(req: AgentRequest):
    try:
        return run_fadan_agent(farmer_id=req.farmer_id, user_message=req.message, simulate_crisis=req.simulate_crisis)
    except Exception as exc:
        return _error(exc)


@app.post("/api/diagnose-leaf")
async def api_diagnose_leaf(
    farmer_id: str = Form("farmer_1"),
    note: str = Form(""),
    image: UploadFile = File(...),
):
    try:
        image_bytes = await image.read()
        return diagnose_leaf_with_context(
            farmer_id=farmer_id,
            image_bytes=image_bytes,
            mime_type=image.content_type or "image/jpeg",
            note=note,
        )
    except Exception as exc:
        return _error(exc)


# Serve the frontend on the same origin: http://127.0.0.1:8000/app/
FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
if FRONTEND_DIR.is_dir():
    app.mount("/app", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")

    @app.get("/app", include_in_schema=False)
    def app_redirect():
        return RedirectResponse("/app/")
