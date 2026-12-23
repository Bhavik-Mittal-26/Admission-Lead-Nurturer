
from contextlib import asynccontextmanager
import re
import logging
import sqlite3
from collections.abc import AsyncIterator
from typing import Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator, model_validator

from backend.contact_manager import (
    build_website_admission_tags,
    create_contact,
    get_admission_contacts,
    update_admission_contact,
)
from backend.contact_manager import get_contact_lead_status
from backend.config import FOLLOWUPS_DB_PATH
from backend.followups import FollowUpService
from backend.followup_worker import FollowUpWorker
from backend.kipps_api import test_kipps_connection
from backend.lead_qualifier import (
    InsufficientQualificationEvidence,
    LeadQualificationInput,
    LeadQualificationResult,
    LeadStatus,
    LeadTemperature,
    qualify_lead,
)
from backend.whatsapp_integration import (
    KippsWhatsAppClient,
    WhatsAppTemplateSend,
)

logger = logging.getLogger("uvicorn.error")
follow_up_service = FollowUpService(FOLLOWUPS_DB_PATH)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    worker = FollowUpWorker(
        follow_up_service,
        status_reader=get_contact_lead_status,
    )
    app.state.followup_worker = worker
    await worker.start()
    try:
        yield
    finally:
        await worker.stop()


app = FastAPI(
    title="Admission Lead Nurturer",
    description=(
        "Admission enquiry, rule-based qualification, and SQLite-persisted "
        "follow-up task execution. Internal task records only; no calls or "
        "messages are sent automatically."
    ),
    version="1.0.0",
    lifespan=lifespan,
)


class StudentEnquiry(BaseModel):
    first_name: str = Field(min_length=1, max_length=255)
    last_name: str = Field(min_length=1, max_length=255)
    phone: str = Field(min_length=1, max_length=50)
    email: str = Field(min_length=3, max_length=254)
    course: str = Field(min_length=1)
    city: str = Field(min_length=1)
    intake: str = Field(min_length=1)

    @field_validator("first_name", "last_name", "phone", "course", "city", "intake")
    @classmethod
    def require_non_whitespace(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Field must not be blank")
        return value

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        value = value.strip()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
            raise ValueError("Enter a valid email address")
        return value


class AdmissionContactUpdate(BaseModel):
    phone: str = Field(min_length=1, max_length=50)
    course: str = Field(min_length=1, max_length=255)
    city: str = Field(min_length=1, max_length=255)
    intake: str = Field(min_length=1, max_length=255)
    lead_status: str = Field(min_length=1, max_length=255)
    lead_temperature: str = Field(min_length=1, max_length=255)

    @field_validator(
        "phone",
        "course",
        "city",
        "intake",
        "lead_status",
        "lead_temperature",
    )
    @classmethod
    def require_non_whitespace(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Field must not be blank")
        return value


class LeadTaggingRetryRequest(BaseModel):
    phone: str = Field(min_length=1, max_length=50)
    course: str = Field(min_length=1, max_length=255)
    city: str = Field(min_length=1, max_length=255)
    intake: str = Field(min_length=1, max_length=255)

    @field_validator("phone", "course", "city", "intake")
    @classmethod
    def require_non_whitespace(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Field must not be blank")
        return value


class FollowUpPhoneRequest(BaseModel):
    phone: str = Field(min_length=1, max_length=50)

    @field_validator("phone")
    @classmethod
    def require_normalizable_phone(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("A contact phone number is required")
        return value


class FollowUpGenerationRequest(FollowUpPhoneRequest):
    lead_temperature: LeadTemperature
    lead_status: LeadStatus

    @model_validator(mode="after")
    def status_matches_temperature(self):
        expected_status = {
            "HOT": "Qualified",
            "WARM": "Follow Up Warm",
            "COLD": "Low Intent",
        }[self.lead_temperature]
        if self.lead_status != expected_status:
            raise ValueError("Lead status must match lead temperature")
        return self


class FollowUpOptOutRequest(FollowUpPhoneRequest):
    opt_out: bool = True


@app.exception_handler(RequestValidationError)
async def request_validation_error_handler(
    request, exc: RequestValidationError
) -> JSONResponse:
    errors = [
        {
            "loc": error["loc"],
            "type": error["type"],
            "msg": error["msg"],
        }
        for error in exc.errors()
    ]
    return JSONResponse(
        status_code=422,
        content={"detail": errors},
    )


@app.get("/")
def home():
    return {
        "message": "Admission Lead Nurturer is running!",
        "status": "success"
    }


@app.get("/health")
def health_check():
    return {
        "status": "healthy"
    }


@app.get("/kipps/test-connection")
async def kipps_test_connection():
    return await test_kipps_connection()


def _whatsapp_failure(result: dict[str, object]) -> None:
    status = result.get("status")
    status_code = {
        "configuration_error": 503,
        "sending_disabled": 503,
        "timeout": 504,
        "connection_error": 502,
        "authentication_failed": 502,
        "upstream_validation_error": 502,
        "upstream_not_found": 502,
        "api_error": 502,
        "invalid_api_response": 502,
        "agent_not_found": 404,
        "template_not_found": 404,
        "template_not_approved": 403,
    }.get(str(status), 502)
    raise HTTPException(
        status_code=status_code,
        detail={
            "status": status,
            "http_status_code": result.get("http_status_code"),
        },
    )


@app.get("/whatsapp/agents/", summary="List Kipps WhatsApp Agents")
async def list_whatsapp_agents():
    result = await KippsWhatsAppClient().list_agents()
    if result["status"] != "ok":
        _whatsapp_failure(result)
    return {
        "status": "ok",
        "http_status_code": result["http_status_code"],
        "agents": result["data"],
    }


@app.get("/whatsapp/templates/", summary="List templates for an Agent")
async def list_whatsapp_templates(agent_uuid: UUID | None = Query(default=None)):
    result = await KippsWhatsAppClient().list_templates(agent_uuid)
    if result["status"] != "ok":
        _whatsapp_failure(result)
    return {
        "status": "ok",
        "http_status_code": result["http_status_code"],
        "templates": result["data"],
    }


@app.get("/whatsapp/template-fields/", summary="Inspect WhatsApp template fields")
async def list_whatsapp_template_fields(
    template_id: str = Query(min_length=1, max_length=255),
    agent_uuid: UUID | None = Query(default=None),
):
    result = await KippsWhatsAppClient().list_template_fields(
        template_id=template_id,
        agent_uuid=agent_uuid,
    )
    if result["status"] != "ok":
        _whatsapp_failure(result)
    return {
        "status": "ok",
        "http_status_code": result["http_status_code"],
        "fields": result["data"],
    }


@app.post(
    "/whatsapp/send-template/",
    summary="Send an approved WhatsApp template",
    description=(
        "Sending is disabled unless KIPPS_WHATSAPP_SEND_ENABLED is true and the "
        "template name is in KIPPS_WHATSAPP_APPROVED_TEMPLATE_NAMES. A successful "
        "response confirms Kipps accepted the request, not message delivery."
    ),
)
async def send_whatsapp_template(request: WhatsAppTemplateSend):
    result = await KippsWhatsAppClient().send_template(request)
    if result["status"] != "request_accepted":
        _whatsapp_failure(result)
    return {
        "status": "request_accepted",
        "http_status_code": result["http_status_code"],
        "delivery_status": "not_confirmed",
    }


@app.get(
    "/whatsapp/conversations/",
    summary="Look up WhatsApp conversations by phone",
)
async def get_whatsapp_conversations(
    phone: str = Query(
        min_length=9,
        max_length=16,
        pattern=r"^\+[1-9]\d{7,14}$",
    ),
    agent: UUID | Literal["all"] | None = Query(default=None),
    campaign: UUID | Literal["all"] | None = Query(default=None),
    has_user_replied: bool | None = Query(default=None),
    page: int | None = Query(default=None, ge=1),
    page_size: int | None = Query(default=None, ge=1, le=100),
):
    result = await KippsWhatsAppClient().get_conversations(
        phone=phone,
        agent=str(agent) if agent is not None else None,
        campaign=str(campaign) if campaign is not None else None,
        has_user_replied=has_user_replied,
        page=page,
        page_size=page_size,
    )
    if result["status"] != "ok":
        _whatsapp_failure(result)
    return {
        "status": "ok",
        "http_status_code": result["http_status_code"],
        "conversations": result["data"],
    }


@app.post("/leads/", status_code=201)
async def create_student_lead(enquiry: StudentEnquiry):
    result = await create_contact(
        first_name=enquiry.first_name,
        last_name=enquiry.last_name,
        phone=enquiry.phone,
        email=str(enquiry.email),
        course=enquiry.course,
        city=enquiry.city,
        intake=enquiry.intake,
    )
    status = result["status"]
    status_code = result["http_status_code"]

    if status == "created":
        effective_tags = build_website_admission_tags(enquiry.course)
        tagging_result = await update_admission_contact(
            phone=enquiry.phone,
            course=enquiry.course,
            city=enquiry.city,
            intake=enquiry.intake,
            admission_tags=effective_tags,
        )
        if tagging_result["status"] == "updated":
            return {
                "status": "created",
                "http_status_code": status_code,
                "tagging_status": "verified",
                "verified_tags": list(effective_tags),
                "campaign_triggered": False,
            }
        raise HTTPException(
            status_code=502,
            detail={
                "status": "tagging_failed",
                "reason": tagging_result["status"],
                "http_status_code": tagging_result.get("http_status_code"),
                "missing_tags": tagging_result.get("missing_tags"),
                "contact_created": True,
                "campaign_triggered": False,
            },
        )
    if status == "already_exists":
        return JSONResponse(
            status_code=200,
            content={"status": status, "http_status_code": status_code},
        )
    if status == "duplicate":
        raise HTTPException(
            status_code=409,
            detail={"status": status, "http_status_code": status_code},
        )
    if status == "upstream_validation_error":
        raise HTTPException(
            status_code=422,
            detail={"status": status, "http_status_code": status_code},
        )
    if status == "authentication_failed":
        raise HTTPException(
            status_code=502,
            detail={"status": status, "http_status_code": status_code},
        )
    if status == "timeout":
        raise HTTPException(status_code=504, detail={"status": status})
    if status == "configuration_error":
        raise HTTPException(status_code=503, detail={"status": status})
    raise HTTPException(
        status_code=502,
        detail={"status": status, "http_status_code": status_code},
    )


@app.post("/leads/retry-tagging/")
async def retry_lead_tagging(request: LeadTaggingRetryRequest):
    effective_tags = build_website_admission_tags(request.course)
    result = await update_admission_contact(
        phone=request.phone,
        course=request.course,
        city=request.city,
        intake=request.intake,
        admission_tags=effective_tags,
    )
    status = result["status"]

    if status == "updated":
        return {
            "status": "tagging_verified",
            "verified_tags": list(effective_tags),
            "tags_added": result.get("tags_added", []),
            "campaign_triggered": False,
        }
    if status == "contact_not_found":
        raise HTTPException(status_code=404, detail=result)
    if status == "contact_not_unique":
        raise HTTPException(status_code=409, detail=result)
    if status == "invalid_phone":
        raise HTTPException(status_code=422, detail=result)
    if status == "configuration_error":
        raise HTTPException(status_code=503, detail={"status": status})
    if status == "timeout":
        raise HTTPException(status_code=504, detail={"status": status})
    raise HTTPException(status_code=502, detail=result)


@app.patch("/leads/admission-data/")
async def update_student_admission_data(update: AdmissionContactUpdate):
    result = await update_admission_contact(
        phone=update.phone,
        course=update.course,
        city=update.city,
        intake=update.intake,
        lead_status=update.lead_status,
        lead_temperature=update.lead_temperature,
    )
    status = result["status"]

    if status == "updated":
        return result
    if status == "contact_not_found":
        raise HTTPException(status_code=404, detail=result)
    if status == "contact_not_unique":
        raise HTTPException(status_code=409, detail=result)
    if status == "upstream_validation_error":
        raise HTTPException(status_code=422, detail=result)
    if status == "configuration_error":
        raise HTTPException(status_code=503, detail={"status": status})
    if status == "timeout":
        raise HTTPException(status_code=504, detail={"status": status})
    raise HTTPException(status_code=502, detail=result)


@app.post(
    "/leads/qualify/",
    response_model=LeadQualificationResult,
)
async def qualify_student_lead(responses: LeadQualificationInput):
    request_id = uuid4().hex[:12]
    try:
        qualification = qualify_lead(responses)
    except InsufficientQualificationEvidence as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "status": "insufficient_information",
                "missing_information": [
                    item.model_dump() for item in exc.missing_information
                ],
                "next_question": exc.next_question,
            },
        ) from exc
    logger.info("Lead qualification started; request_id=%s", request_id)
    kipps_result = await update_admission_contact(
        phone=responses.phone,
        lead_status=qualification.lead_status,
        lead_temperature=qualification.lead_temperature,
        ensure_entities=False,
        preserve_tags=True,
        request_id=request_id,
    )

    if kipps_result["status"] == "updated":
        try:
            follow_up_service.generate_for_lead(
                phone=responses.phone,
                lead_temperature=qualification.lead_temperature,
                lead_status=qualification.lead_status,
            )
        except (sqlite3.Error, OSError) as exc:
            logger.error(
                "Follow-up persistence failed; request_id=%s error_type=%s",
                request_id,
                type(exc).__name__,
            )
            raise HTTPException(
                status_code=503,
                detail={"status": "follow_up_persistence_failed"},
            ) from exc
        logger.info(
            "Lead qualification completed; request_id=%s temperature=%s status=%s",
            request_id,
            qualification.lead_temperature,
            qualification.lead_status,
        )
        return qualification

    status = kipps_result["status"]
    status_code = {
        "invalid_phone": 422,
        "contact_not_found": 404,
        "contact_not_unique": 409,
        "contact_identity_mismatch": 409,
        "upstream_validation_error": 422,
        "configuration_error": 503,
        "timeout": 504,
    }.get(status, 502)
    logger.warning(
        "Lead qualification Kipps sync failed; request_id=%s reason=%s",
        request_id,
        status,
    )
    raise HTTPException(
        status_code=status_code,
        detail={
            "status": "kipps_update_failed",
            "reason": status,
            "http_status_code": kipps_result["http_status_code"],
        },
    )


def _kipps_analytics_error(result: dict[str, object]) -> HTTPException:
    status = str(result["status"])
    status_code = {
        "configuration_error": 503,
        "timeout": 504,
        "connection_error": 502,
        "authentication_failed": 502,
        "upstream_validation_error": 502,
        "invalid_api_response": 502,
    }.get(status, 502)
    return HTTPException(
        status_code=status_code,
        detail={
            "status": "kipps_contact_analytics_unavailable",
            "reason": status,
        },
    )


@app.get(
    "/analytics/contacts",
    summary="List dashboard-safe admission contacts",
)
async def analytics_contacts():
    result = await get_admission_contacts(limit=100)
    if result["status"] != "ok":
        raise _kipps_analytics_error(result)
    return {
        "contacts": result["contacts"],
        "retrieved_count": result["retrieved_count"],
        "admission_count": result["admission_count"],
        "data_coverage": (
            "Contact analytics currently cover the first 100 retrieved "
            "Kipps.AI contacts because pagination is not yet verified."
        ),
    }


@app.get(
    "/analytics/summary",
    summary="Get read-only dashboard summary",
)
async def analytics_summary():
    contact_result = await get_admission_contacts(limit=100)
    if contact_result["status"] != "ok":
        raise _kipps_analytics_error(contact_result)

    try:
        followup_counts = follow_up_service.get_status_counts()
    except (sqlite3.Error, OSError) as exc:
        logger.error(
            "Follow-up analytics database read failed; error_type=%s",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=503,
            detail={"status": "follow_up_database_unavailable"},
        ) from exc

    contacts = contact_result["contacts"]
    temperature_counts = {
        temperature: sum(
            1
            for contact in contacts
            if contact["lead_temperature"] == temperature
        )
        for temperature in ("HOT", "WARM", "COLD", "UNCLASSIFIED")
    }
    return {
        "total_admission_enquiries": contact_result["admission_count"],
        "hot_leads": temperature_counts["HOT"],
        "warm_leads": temperature_counts["WARM"],
        "cold_leads": temperature_counts["COLD"],
        "unclassified_leads": temperature_counts["UNCLASSIFIED"],
        "pending_followups": followup_counts["pending"],
        "completed_followups": followup_counts["completed"],
        "failed_followups": followup_counts["failed"],
        "cancelled_followups": followup_counts["cancelled"],
        "processing_followups": followup_counts["processing"],
        "retrieved_contact_count": contact_result["retrieved_count"],
        "data_coverage": (
            "Contact analytics currently cover the first 100 retrieved "
            "Kipps.AI contacts because pagination is not yet verified."
        ),
    }


@app.post(
    "/follow-ups/generate/",
    summary="Generate persistent follow-up tasks",
    description=(
        "Creates idempotent SQLite follow-up records for a lead. This does not "
        "place calls or send WhatsApp messages."
    ),
)
def generate_lead_followups(request: FollowUpGenerationRequest):
    try:
        return follow_up_service.generate_for_lead(
            phone=request.phone,
            lead_temperature=request.lead_temperature,
            lead_status=request.lead_status,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={"status": "invalid_follow_up_request"},
        ) from exc
    except (sqlite3.Error, OSError) as exc:
        logger.error("Follow-up persistence failed; error_type=%s", type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail={"status": "follow_up_persistence_failed"},
        ) from exc


@app.get(
    "/follow-ups/pending/",
    summary="List pending follow-up tasks",
)
def list_pending_followups(phone: str | None = Query(default=None)):
    try:
        return {"followups": follow_up_service.list_pending(phone)}
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={"status": "invalid_phone"},
        ) from exc
    except (sqlite3.Error, OSError) as exc:
        logger.error("Follow-up database read failed; error_type=%s", type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail={"status": "follow_up_database_unavailable"},
        ) from exc


@app.get(
    "/follow-ups/failed/",
    summary="List failed follow-up tasks and retry details",
)
def list_failed_followups():
    try:
        return {"followups": follow_up_service.list_failed()}
    except (sqlite3.Error, OSError) as exc:
        logger.error("Follow-up failure list failed; error_type=%s", type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail={"status": "follow_up_database_unavailable"},
        ) from exc


@app.get(
    "/follow-ups/completed/",
    summary="List completed internal follow-up tasks",
)
def list_completed_followups():
    try:
        return {"followups": follow_up_service.list_completed()}
    except (sqlite3.Error, OSError) as exc:
        logger.error(
            "Follow-up completed list failed; error_type=%s",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=503,
            detail={"status": "follow_up_database_unavailable"},
        ) from exc


@app.get(
    "/follow-ups/cancelled/",
    summary="List cancelled internal follow-up tasks",
)
def list_cancelled_followups():
    try:
        return {"followups": follow_up_service.list_cancelled()}
    except (sqlite3.Error, OSError) as exc:
        logger.error(
            "Follow-up cancelled list failed; error_type=%s",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=503,
            detail={"status": "follow_up_database_unavailable"},
        ) from exc


@app.post(
    "/follow-ups/{followup_id}/complete/",
    summary="Mark a follow-up task completed",
)
def complete_followup(followup_id: str):
    try:
        followup = follow_up_service.complete(followup_id)
    except (sqlite3.Error, OSError) as exc:
        logger.error("Follow-up completion failed; error_type=%s", type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail={"status": "follow_up_database_unavailable"},
        ) from exc
    if followup is None:
        raise HTTPException(
            status_code=404,
            detail={"status": "followup_not_pending"},
        )
    return followup


@app.post(
    "/follow-ups/cancel/",
    summary="Cancel pending tasks for a contact",
)
def cancel_lead_followups(request: FollowUpPhoneRequest):
    try:
        cancelled_count = follow_up_service.cancel_pending(request.phone)
        return {"status": "cancelled", "cancelled_count": cancelled_count}
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={"status": "invalid_phone"},
        ) from exc
    except (sqlite3.Error, OSError) as exc:
        logger.error("Follow-up cancellation failed; error_type=%s", type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail={"status": "follow_up_database_unavailable"},
        ) from exc


@app.post(
    "/follow-ups/opt-out/",
    summary="Opt a contact out of future follow-ups",
)
def update_followup_opt_out(request: FollowUpOptOutRequest):
    try:
        return follow_up_service.set_opt_out(
            phone=request.phone,
            opt_out=request.opt_out,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={"status": "invalid_phone"},
        ) from exc
    except (sqlite3.Error, OSError) as exc:
        logger.error("Follow-up opt-out update failed; error_type=%s", type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail={"status": "follow_up_database_unavailable"},
        ) from exc
