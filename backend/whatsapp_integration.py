import logging
import re
from typing import Any
from uuid import UUID, uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from backend.config import (
    KIPPS_API_KEY,
    KIPPS_BASE_URL,
    WHATSAPP_APPROVED_TEMPLATE_NAMES,
    WHATSAPP_SEND_ENABLED,
)
from backend.kipps_api import kipps_headers


logger = logging.getLogger("uvicorn.error")

AGENTS_PATH = "/integrations/external/whatsapp/agents/"
SEND_TEMPLATE_PATH = "/integrations/external/whatsapp/send-template/"
TEMPLATE_FIELDS_PATH = "/integrations/external/whatsapp/template-fields/"
TEMPLATES_PATH = "/integrations/external/whatsapp/templates/"
CONVERSATIONS_PATH = "/integrations/whatsapp-conversation-by-number/"
_E164_PHONE = re.compile(r"^\+[1-9]\d{7,14}$")
_SENSITIVE_RESPONSE_KEY = re.compile(
    r"(authorization|access.?token|api.?key|secret|password|token)",
    re.IGNORECASE,
)


class WhatsAppAgent(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    name: str
    template_count: int


class WhatsAppTemplate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    name: str
    language: str | None
    category: str | None


class WhatsAppTemplateField(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    label: str
    type: str
    required: bool


class WhatsAppTemplateSend(BaseModel):
    agent_uuid: UUID
    to: str = Field(
        min_length=9,
        max_length=16,
        description="A single recipient phone number in E.164 format.",
    )
    template_name: str = Field(min_length=1, max_length=255)
    parameters: JsonValue | None = Field(
        default=None,
        description="JSON passed through to Kipps; use the selected template's fields.",
    )
    conversation_id: UUID | None = None
    template_components: JsonValue | None = Field(
        default=None,
        description="Optional JSON passed through to Kipps without reshaping.",
    )

    @field_validator("to")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        normalized = value.strip()
        if not _E164_PHONE.fullmatch(normalized):
            raise ValueError("Recipient must be an E.164 phone number")
        return normalized

    @field_validator("template_name")
    @classmethod
    def validate_template_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Template name must not be blank")
        return normalized


def _failure(response: httpx.Response) -> dict[str, Any]:
    if response.status_code in (401, 403):
        status = "authentication_failed"
    elif response.status_code in (400, 422):
        status = "upstream_validation_error"
    elif response.status_code == 404:
        status = "upstream_not_found"
    else:
        status = "api_error"
    return {"status": status, "http_status_code": response.status_code}


def _redact_response(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: (
                "[redacted]"
                if _SENSITIVE_RESPONSE_KEY.search(str(key))
                else _redact_response(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_response(item) for item in value]
    return value


class KippsWhatsAppClient:
    def __init__(self) -> None:
        self.request_id = uuid4().hex[:12]

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str | int | bool] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not KIPPS_API_KEY or not KIPPS_BASE_URL:
            return {"status": "configuration_error", "http_status_code": None}

        try:
            async with httpx.AsyncClient(
                timeout=10.0,
                headers=kipps_headers(),
            ) as client:
                response = await client.request(
                    method,
                    f"{KIPPS_BASE_URL}{path}",
                    params=params,
                    json=json_body,
                )
        except httpx.TimeoutException:
            logger.warning(
                "Kipps WhatsApp request timed out; request_id=%s",
                self.request_id,
            )
            return {"status": "timeout", "http_status_code": None}
        except httpx.RequestError:
            logger.warning(
                "Kipps WhatsApp connection failed; request_id=%s",
                self.request_id,
            )
            return {"status": "connection_error", "http_status_code": None}

        if not response.is_success:
            logger.warning(
                "Kipps WhatsApp API error; request_id=%s operation=%s http_status=%d",
                self.request_id,
                path.rsplit("/", 2)[-2],
                response.status_code,
            )
            return _failure(response)

        try:
            data = response.json()
        except ValueError:
            logger.warning(
                "Kipps WhatsApp response was not JSON; request_id=%s",
                self.request_id,
            )
            return {
                "status": "invalid_api_response",
                "http_status_code": response.status_code,
            }

        logger.info(
            "Kipps WhatsApp API request completed; request_id=%s http_status=%d",
            self.request_id,
            response.status_code,
        )
        return {
            "status": "ok",
            "http_status_code": response.status_code,
            "data": data,
        }

    async def list_agents(self) -> dict[str, Any]:
        result = await self._request("GET", AGENTS_PATH)
        if result["status"] != "ok":
            return result
        data = result["data"]
        if not isinstance(data, list):
            return {
                "status": "invalid_api_response",
                "http_status_code": result["http_status_code"],
            }
        try:
            agents = [WhatsAppAgent.model_validate(item) for item in data]
        except (TypeError, ValueError):
            return {
                "status": "invalid_api_response",
                "http_status_code": result["http_status_code"],
            }
        return {
            **result,
            "data": [agent.model_dump(mode="json") for agent in agents],
        }

    async def list_templates(self, agent_uuid: UUID | None = None) -> dict[str, Any]:
        params = {"agent_uuid": str(agent_uuid)} if agent_uuid else None
        result = await self._request("GET", TEMPLATES_PATH, params=params)
        if result["status"] != "ok":
            return result
        data = result["data"]
        if not isinstance(data, list):
            return {
                "status": "invalid_api_response",
                "http_status_code": result["http_status_code"],
            }
        try:
            templates = [WhatsAppTemplate.model_validate(item) for item in data]
        except (TypeError, ValueError):
            return {
                "status": "invalid_api_response",
                "http_status_code": result["http_status_code"],
            }
        return {
            **result,
            "data": [template.model_dump(mode="json") for template in templates],
        }

    async def list_template_fields(
        self,
        *,
        template_id: str,
        agent_uuid: UUID | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {"template_id": template_id}
        if agent_uuid:
            params["agent_uuid"] = str(agent_uuid)
        result = await self._request("GET", TEMPLATE_FIELDS_PATH, params=params)
        if result["status"] != "ok":
            return result
        data = result["data"]
        if not isinstance(data, list):
            return {
                "status": "invalid_api_response",
                "http_status_code": result["http_status_code"],
            }
        try:
            fields = [WhatsAppTemplateField.model_validate(item) for item in data]
        except (TypeError, ValueError):
            return {
                "status": "invalid_api_response",
                "http_status_code": result["http_status_code"],
            }
        return {
            **result,
            "data": [field.model_dump() for field in fields],
        }

    async def send_template(self, request: WhatsAppTemplateSend) -> dict[str, Any]:
        if not WHATSAPP_SEND_ENABLED:
            return {"status": "sending_disabled", "http_status_code": None}

        agents_result = await self.list_agents()
        if agents_result["status"] != "ok":
            return agents_result
        if not any(
            agent["id"] == str(request.agent_uuid)
            for agent in agents_result["data"]
        ):
            return {"status": "agent_not_found", "http_status_code": 404}

        templates_result = await self.list_templates(request.agent_uuid)
        if templates_result["status"] != "ok":
            return templates_result
        matching_template = next(
            (
                template
                for template in templates_result["data"]
                if template["name"] == request.template_name
            ),
            None,
        )
        if matching_template is None:
            return {"status": "template_not_found", "http_status_code": 404}
        approved_names = {name.casefold() for name in WHATSAPP_APPROVED_TEMPLATE_NAMES}
        if request.template_name.casefold() not in approved_names:
            return {"status": "template_not_approved", "http_status_code": 403}

        payload = request.model_dump(mode="json", exclude_none=True)
        result = await self._request(
            "POST",
            SEND_TEMPLATE_PATH,
            json_body=payload,
        )
        if result["status"] != "ok":
            return result
        if not isinstance(result["data"], dict):
            return {
                "status": "invalid_api_response",
                "http_status_code": result["http_status_code"],
            }
        return {
            "status": "request_accepted",
            "http_status_code": result["http_status_code"],
        }

    async def get_conversations(
        self,
        *,
        phone: str,
        agent: str | None = None,
        campaign: str | None = None,
        has_user_replied: bool | None = None,
        page: int | None = None,
        page_size: int | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str | int | bool] = {"search": phone}
        for key, value in {
            "agent": agent,
            "campaign": campaign,
            "has_user_replied": has_user_replied,
            "page": page,
            "page_size": page_size,
        }.items():
            if value is not None:
                params[key] = value
        result = await self._request("GET", CONVERSATIONS_PATH, params=params)
        if result["status"] == "ok":
            if not isinstance(result["data"], dict):
                return {
                    "status": "invalid_api_response",
                    "http_status_code": result["http_status_code"],
                }
            result["data"] = _redact_response(result["data"])
        return result
