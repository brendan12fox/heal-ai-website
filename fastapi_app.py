from fastapi import FastAPI, Header, Request
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel
from openai import OpenAI
import os
import secrets
from datetime import datetime
from dotenv import load_dotenv
import uvicorn
from utils.pdf_export import create_pdf_from_text
from utils.google_sheets import log_resource_search, log_perioperative_usage
from utils.referral_board import (
    FOLLOW_UP_DAYS,
    NOT_CONNECTED_REASONS,
    OVERDUE_DAYS,
    STATUSES,
    IdentifierError,
    check_no_identifiers,
    list_referrals,
    save_referrals_batch,
    storage_label,
    update_status,
)
from utils.resource_search import build_prompt, format_constraints, parse_resource_names
from utils.workspace_vocab import list_sites, list_units, remember_workspace

load_dotenv()

app = FastAPI()

# Templates and static files
templates = Jinja2Templates(directory="templates")
app.mount("/static", StaticFiles(directory="static"), name="static")

# OpenAI client
openai_api_key = os.getenv("OPENAI_API_KEY")
if not openai_api_key:
    raise ValueError("OPENAI_API_KEY environment variable must be set")
client = OpenAI(api_key=openai_api_key)

# Model used for resource lookups; it searches the live web via OpenAI's web_search tool.
SEARCH_MODEL = os.getenv("OPENAI_SEARCH_MODEL", "gpt-5.4-mini")


def search_resources_web(prompt: str) -> str:
    """Ask the model to find resources, letting it search the web for current listings."""
    kwargs = {}
    if SEARCH_MODEL.startswith(("gpt-5", "o")):
        kwargs["reasoning"] = {"effort": "low"}
    response = client.responses.create(
        model=SEARCH_MODEL,
        tools=[{"type": "web_search"}],
        instructions=(
            "You are a helpful assistant that finds local community resources. "
            "Search the web to confirm each organization exists and its address, phone and website are current."
        ),
        input=prompt,
        **kwargs,
    )
    return response.output_text.replace("?utm_source=openai", "").strip()

# Request models
class ResourceRequest(BaseModel):
    category: str
    zip_code: str
    language: str = "English"
    population: list[str] = []
    coverage: list[str] = []
    mode: str = "Quick Find"
    exclude_orgs: list[str] = []
    result_count: int = 5


class ReferralBatchCreateRequest(BaseModel):
    pin: str
    zip_code: str
    category: str
    resource_names: list[str]
    criteria: str = ""
    site: str = ""
    unit: str = ""


class CareTeamUnlockRequest(BaseModel):
    pin: str
    acknowledged: bool = False


class WorkspaceRememberRequest(BaseModel):
    pin: str
    site: str = ""
    unit: str = ""


class ReferralUpdateRequest(BaseModel):
    pin: str
    referral_id: str
    status: str
    reason: str = ""

class ResourcePDFRequest(BaseModel):
    category: str
    zip_code: str
    language: str
    result: str

class InstructionRequest(BaseModel):
    instruction_type: str
    language: str
    reading_level: str
    procedure: str

@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    return templates.TemplateResponse(request, "index.html")

@app.get("/resource-finder", response_class=HTMLResponse)
async def resource_finder(request: Request):
    return templates.TemplateResponse(request, "resource_finder.html")

@app.get("/perioperative", response_class=HTMLResponse)
async def perioperative(request: Request):
    return templates.TemplateResponse(request, "perioperative.html")

def _pin_ok(pin: str | None) -> bool:
    # No default PIN: if CARE_TEAM_PIN is not set, the Care Team side stays locked.
    expected = os.getenv("CARE_TEAM_PIN", "")
    return bool(expected) and bool(pin) and secrets.compare_digest(pin, expected)


def _unauthorized() -> JSONResponse:
    return JSONResponse({"success": False, "error": "Unauthorized"}, status_code=401)


@app.post("/api/find-resources")
async def find_resources(request: ResourceRequest):
    """Find community resources using OpenAI"""
    constraints = format_constraints(request.population, request.coverage)
    prompt = build_prompt(
        request.category,
        request.zip_code,
        constraints,
        request.language,
        count=max(1, min(request.result_count, 5)),
        exclude_orgs=request.exclude_orgs or None,
    )

    try:
        result = await run_in_threadpool(search_resources_web, prompt)

        try:
            log_resource_search(
                zip_code=request.zip_code,
                category=request.category,
                language=request.language,
                mode=request.mode,
                criteria=constraints or "",
            )
        except Exception:
            pass
        
        return JSONResponse({"success": True, "result": result})
    except Exception as e:
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)


@app.post("/api/care-team/unlock")
async def care_team_unlock(request: CareTeamUnlockRequest):
    if not os.getenv("CARE_TEAM_PIN"):
        return JSONResponse(
            {"success": False, "error": "Care Team is not set up on this server yet (CARE_TEAM_PIN missing)."},
            status_code=503,
        )
    if not request.acknowledged:
        return JSONResponse(
            {"success": False, "error": "Please read and accept the Care Team terms first."},
            status_code=400,
        )
    if _pin_ok(request.pin):
        print(f"Care Team unlocked with terms acknowledged at {datetime.now():%Y-%m-%d %H:%M}")
        return JSONResponse({"success": True, "storage": storage_label()})
    return JSONResponse({"success": False, "error": "That PIN didn’t match."}, status_code=401)


@app.get("/api/workspace/vocab")
async def workspace_vocab(site: str = "", x_care_pin: str | None = Header(default=None)):
    if not _pin_ok(x_care_pin):
        return _unauthorized()
    return JSONResponse({"success": True, "sites": list_sites(), "units": list_units(site)})


@app.post("/api/workspace/remember")
async def workspace_remember(request: WorkspaceRememberRequest):
    if not _pin_ok(request.pin):
        return _unauthorized()
    try:
        site = check_no_identifiers("Site", request.site)
        unit = check_no_identifiers("Unit", request.unit)
    except IdentifierError as e:
        return JSONResponse({"success": False, "error": str(e)}, status_code=400)
    site, unit = remember_workspace(site, unit)
    if not site and not unit:
        return JSONResponse({"success": False, "error": "Enter at least a site or unit."}, status_code=400)
    return JSONResponse({"success": True, "site": site, "unit": unit})


@app.get("/api/referrals")
async def get_referrals(
    status: str = "All",
    site: str = "",
    unit: str = "",
    scope: str = "all",
    x_care_pin: str | None = Header(default=None),
):
    if not _pin_ok(x_care_pin):
        return _unauthorized()
    rows = await run_in_threadpool(list_referrals, site, unit, scope)
    if status and status != "All":
        rows = [r for r in rows if r.get("status") == status]
    return JSONResponse(
        {
            "success": True,
            "referrals": rows,
            "statuses": STATUSES,
            "reasons": NOT_CONNECTED_REASONS,
            "follow_up_days": FOLLOW_UP_DAYS,
            "overdue_days": OVERDUE_DAYS,
        }
    )


@app.post("/api/referrals/batch")
async def create_referrals_batch(request: ReferralBatchCreateRequest):
    if not _pin_ok(request.pin):
        return _unauthorized()
    names = [n.strip() for n in request.resource_names if n.strip()]
    if not names:
        return JSONResponse({"success": False, "error": "Select at least one resource"}, status_code=400)
    try:
        code, rows = await run_in_threadpool(
            lambda: save_referrals_batch(
                zip_code=request.zip_code,
                category=request.category,
                resource_names=names,
                criteria=request.criteria,
                site=request.site,
                unit=request.unit,
            )
        )
    except IdentifierError as e:
        return JSONResponse({"success": False, "error": str(e)}, status_code=400)
    return JSONResponse({"success": True, "referral_code": code, "referrals": rows})


@app.patch("/api/referrals")
async def patch_referral(request: ReferralUpdateRequest):
    if not _pin_ok(request.pin):
        return _unauthorized()
    if request.status == "Not connected" and request.reason not in NOT_CONNECTED_REASONS:
        return JSONResponse({"success": False, "error": "Pick a reason it didn't connect."}, status_code=400)
    updated = await run_in_threadpool(update_status, request.referral_id, request.status, request.reason)
    if not updated:
        return JSONResponse({"success": False, "error": "Referral not found"}, status_code=404)
    return JSONResponse({"success": True, "referral": updated})

@app.post("/api/generate-instructions")
async def generate_instructions(request: InstructionRequest):
    """Generate perioperative instructions using OpenAI"""
    base_behavior = (
        "You are a medical communication expert. Your task is to translate clinical documents "
        "into plain language for patients with limited health literacy. Your tone should be clear, empathetic, and respectful. "
        "Avoid medical jargon unless defined simply. Use short sentences, bullet points, and bold section headers."
    )

    if request.instruction_type == "Post-Op":
        prompt = (
            f"{base_behavior} Rewrite the post-operative instructions for a {request.procedure}. "
            f"Translate the output into {request.language} at a {request.reading_level} reading level. "
            "Include the following sections: 1) Wound Care, 2) Pain Management, 3) Activity Restrictions, "
            "4) Diet, 5) When to Call the Doctor (Red Flag Symptoms), and 6) Follow-Up Instructions. "
            "Make the instructions actionable and easy to follow at home."
        )
    else:
        prompt = (
            f"{base_behavior} Write a simplified pre-operative surgical consent explanation for a {request.procedure}. "
            f"Translate the output into {request.language} at a {request.reading_level} reading level. "
            "Include the following sections: 1) What the procedure is, 2) Why it is needed, "
            "3) Risks and complications, 4) Benefits, 5) Alternatives (including doing nothing), "
            "6) Recovery expectations, and 7) Patient rights (right to ask questions and refuse). "
            "Use language a family member without medical training can understand."
        )

    try:
        response = client.chat.completions.create(
            model="gpt-4o",
            messages=[
                {"role": "system", "content": "You are a medical writer helping patients understand surgical instructions."},
                {"role": "user", "content": prompt}
            ],
            temperature=0.4
        )
        result = response.choices[0].message.content.strip()
        
        # Log to Google Sheets (non-blocking)
        try:
            log_perioperative_usage(
                instruction_type=request.instruction_type,
                language=request.language,
                reading_level=request.reading_level,
                procedure=request.procedure
            )
        except Exception:
            # Don't fail the request if logging fails
            pass
        
        return JSONResponse({"success": True, "result": result})
    except Exception as e:
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)

@app.post("/api/generate-pdf")
async def generate_pdf(request: InstructionRequest):
    """Generate PDF from instructions"""
    base_behavior = (
        "You are a medical communication expert. Your task is to translate clinical documents "
        "into plain language for patients with limited health literacy. Your tone should be clear, empathetic, and respectful. "
        "Avoid medical jargon unless defined simply. Use short sentences, bullet points, and bold section headers."
    )

    if request.instruction_type == "Post-Op":
        prompt = (
            f"{base_behavior} Rewrite the post-operative instructions for a {request.procedure}. "
            f"Translate the output into {request.language} at a {request.reading_level} reading level. "
            "Include the following sections: 1) Wound Care, 2) Pain Management, 3) Activity Restrictions, "
            "4) Diet, 5) When to Call the Doctor (Red Flag Symptoms), and 6) Follow-Up Instructions. "
            "Make the instructions actionable and easy to follow at home."
        )
    else:
        prompt = (
            f"{base_behavior} Write a simplified pre-operative surgical consent explanation for a {request.procedure}. "
            f"Translate the output into {request.language} at a {request.reading_level} reading level. "
            "Include the following sections: 1) What the procedure is, 2) Why it is needed, "
            "3) Risks and complications, 4) Benefits, 5) Alternatives (including doing nothing), "
            "6) Recovery expectations, and 7) Patient rights (right to ask questions and refuse). "
            "Use language a family member without medical training can understand."
        )

    try:
        response = client.chat.completions.create(
            model="gpt-4o",
            messages=[
                {"role": "system", "content": "You are a medical writer helping patients understand surgical instructions."},
                {"role": "user", "content": prompt}
            ],
            temperature=0.4
        )
        result = response.choices[0].message.content.strip()
        
        # Log to Google Sheets (non-blocking) - PDF generation counts as usage too
        try:
            log_perioperative_usage(
                instruction_type=request.instruction_type,
                language=request.language,
                reading_level=request.reading_level,
                procedure=request.procedure
            )
        except Exception as log_error:
            # Don't fail the request if logging fails
            pass
        
        # Generate PDF
        title = f"{request.instruction_type} Instructions: {request.procedure}"
        pdf_path = create_pdf_from_text(result, title=title)
        
        # Return PDF file
        filename = f"{request.instruction_type.lower()}_{request.procedure.replace(' ', '_')}.pdf"
        return FileResponse(
            pdf_path,
            media_type="application/pdf",
            filename=filename
        )
    except Exception as e:
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)

@app.post("/api/generate-resource-pdf")
async def generate_resource_pdf(request: ResourcePDFRequest):
    """Generate PDF from resource finder results"""
    try:
        # Generate PDF from the resource results
        title = f"Community Resources: {request.category} - ZIP {request.zip_code}"
        pdf_path = create_pdf_from_text(request.result, title=title)
        
        # Return PDF file
        filename = f"resources_{request.category.replace(' ', '_')}_{request.zip_code}.pdf"
        return FileResponse(
            pdf_path,
            media_type="application/pdf",
            filename=filename
        )
    except Exception as e:
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8502)

