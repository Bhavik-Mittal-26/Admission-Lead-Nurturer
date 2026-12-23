import json
import unittest
from unittest.mock import patch
from uuid import UUID

import httpx

from backend import whatsapp_integration
from backend.whatsapp_integration import KippsWhatsAppClient, WhatsAppTemplateSend


_RealAsyncClient = httpx.AsyncClient
AGENT_ID = "7f6c0d0e-5d6e-4e16-9f62-123456789abc"
SYNTHETIC_PHONE = "+15555550199"


class MockWhatsAppKippsAPI:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.sent_payloads: list[dict] = []
        self.status_overrides: dict[str, int] = {}
        self.templates = [
            {
                "id": "admission_brochure",
                "name": "admission_brochure",
                "language": "en",
                "category": "UTILITY",
            }
        ]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path in self.status_overrides:
            status_code = self.status_overrides[request.url.path]
            return httpx.Response(
                status_code,
                json={"detail": "private upstream error"},
                request=request,
            )
        if request.headers.get("Authorization") != "Api-Key mock-api-key":
            return httpx.Response(401, json={"detail": "Unauthorized"}, request=request)
        if request.method == "GET" and request.url.path.endswith("/agents/"):
            return httpx.Response(
                200,
                json=[
                    {
                        "id": AGENT_ID,
                        "name": "Admissions Agent",
                        "template_count": 1,
                    }
                ],
                request=request,
            )
        if request.method == "GET" and request.url.path.endswith("/templates/"):
            return httpx.Response(
                200,
                json=self.templates,
                request=request,
            )
        if request.method == "GET" and request.url.path.endswith("/template-fields/"):
            return httpx.Response(
                200,
                json=[
                    {
                        "name": "student_name",
                        "label": "Student name",
                        "type": "text",
                        "required": True,
                    }
                ],
                request=request,
            )
        if request.method == "POST" and request.url.path.endswith("/send-template/"):
            self.sent_payloads.append(json.loads(request.content))
            return httpx.Response(
                200,
                json={"status": "sent", "access_token": "private-response-token"},
                request=request,
            )
        if request.method == "GET" and request.url.path.endswith(
            "/whatsapp-conversation-by-number/"
        ):
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "phone": SYNTHETIC_PHONE,
                            "message": "Synthetic conversation",
                            "access_token": "private-response-token",
                        }
                    ]
                },
                request=request,
            )
        return httpx.Response(404, json={"detail": "Not found"}, request=request)

    def make_client(self, *args, **kwargs) -> httpx.AsyncClient:
        return _RealAsyncClient(
            *args,
            transport=httpx.MockTransport(self.handle),
            **kwargs,
        )


class WhatsAppIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.api = MockWhatsAppKippsAPI()

    def _patched_client(self):
        return patch(
            "backend.whatsapp_integration.httpx.AsyncClient",
            side_effect=self.api.make_client,
        )

    def _patched_configuration(self, *, sending_enabled: bool = False):
        return (
            patch.object(whatsapp_integration, "KIPPS_API_KEY", "mock-api-key"),
            patch.object(whatsapp_integration, "KIPPS_BASE_URL", "https://kipps.test"),
            patch.object(
                whatsapp_integration,
                "kipps_headers",
                return_value={"Authorization": "Api-Key mock-api-key"},
            ),
            patch.object(
                whatsapp_integration,
                "WHATSAPP_SEND_ENABLED",
                sending_enabled,
            ),
            patch.object(
                whatsapp_integration,
                "WHATSAPP_APPROVED_TEMPLATE_NAMES",
                frozenset({"admission_brochure"}),
            ),
        )

    async def _run_with_configuration(self, awaitable, *, sending_enabled=False):
        patches = self._patched_configuration(sending_enabled=sending_enabled)
        with (
            patches[0],
            patches[1],
            patches[2],
            patches[3],
            patches[4],
            self._patched_client(),
        ):
            return await awaitable

    async def test_agent_discovery_uses_documented_response(self) -> None:
        result = await self._run_with_configuration(
            KippsWhatsAppClient().list_agents()
        )

        self.assertEqual(result["status"], "ok")
        self.assertEqual(
            result["data"],
            [
                {
                    "id": AGENT_ID,
                    "name": "Admissions Agent",
                    "template_count": 1,
                }
            ],
        )
        self.assertTrue(all(request.method == "GET" for request in self.api.requests))

    async def test_template_and_field_discovery_use_agent_parameters(self) -> None:
        templates = await self._run_with_configuration(
            KippsWhatsAppClient().list_templates(UUID(AGENT_ID))
        )
        fields = await self._run_with_configuration(
            KippsWhatsAppClient().list_template_fields(
                template_id="admission_brochure",
                agent_uuid=UUID(AGENT_ID),
            )
        )

        self.assertEqual(templates["data"][0]["name"], "admission_brochure")
        self.assertEqual(fields["data"][0]["name"], "student_name")
        self.assertEqual(
            dict(self.api.requests[0].url.params),
            {"agent_uuid": AGENT_ID},
        )
        self.assertEqual(
            dict(self.api.requests[1].url.params),
            {"template_id": "admission_brochure", "agent_uuid": AGENT_ID},
        )

    async def test_successful_send_requires_discovered_agent_and_approved_template(self):
        request = WhatsAppTemplateSend(
            agent_uuid=AGENT_ID,
            to=SYNTHETIC_PHONE,
            template_name="admission_brochure",
            parameters=["Synthetic Student"],
        )
        result = await self._run_with_configuration(
            KippsWhatsAppClient().send_template(request),
            sending_enabled=True,
        )

        self.assertEqual(result, {"status": "request_accepted", "http_status_code": 200})
        self.assertEqual(
            self.api.sent_payloads,
            [
                {
                    "agent_uuid": AGENT_ID,
                    "to": SYNTHETIC_PHONE,
                    "template_name": "admission_brochure",
                    "parameters": ["Synthetic Student"],
                }
            ],
        )

    async def test_unknown_template_is_not_sent(self) -> None:
        self.api.templates = []
        request = WhatsAppTemplateSend(
            agent_uuid=AGENT_ID,
            to=SYNTHETIC_PHONE,
            template_name="not_available",
        )
        result = await self._run_with_configuration(
            KippsWhatsAppClient().send_template(request),
            sending_enabled=True,
        )

        self.assertEqual(result["status"], "template_not_found")
        self.assertEqual(self.api.sent_payloads, [])

    async def test_missing_agent_is_not_sent(self) -> None:
        request = WhatsAppTemplateSend(
            agent_uuid="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            to=SYNTHETIC_PHONE,
            template_name="admission_brochure",
        )
        result = await self._run_with_configuration(
            KippsWhatsAppClient().send_template(request),
            sending_enabled=True,
        )

        self.assertEqual(result["status"], "agent_not_found")
        self.assertEqual(self.api.sent_payloads, [])

    async def test_sending_requires_flag_and_allowlisted_template(self) -> None:
        request = WhatsAppTemplateSend(
            agent_uuid=AGENT_ID,
            to=SYNTHETIC_PHONE,
            template_name="admission_brochure",
        )
        disabled = await self._run_with_configuration(
            KippsWhatsAppClient().send_template(request),
            sending_enabled=False,
        )
        self.assertEqual(disabled["status"], "sending_disabled")
        self.assertEqual(self.api.requests, [])

        with (
            patch.object(whatsapp_integration, "KIPPS_API_KEY", "mock-api-key"),
            patch.object(
                whatsapp_integration,
                "KIPPS_BASE_URL",
                "https://kipps.test",
            ),
            patch.object(
                whatsapp_integration,
                "kipps_headers",
                return_value={"Authorization": "Api-Key mock-api-key"},
            ),
            patch.object(whatsapp_integration, "WHATSAPP_SEND_ENABLED", True),
            patch.object(
                whatsapp_integration,
                "WHATSAPP_APPROVED_TEMPLATE_NAMES",
                frozenset(),
            ),
            self._patched_client(),
        ):
            rejected = await KippsWhatsAppClient().send_template(request)
        self.assertEqual(rejected["status"], "template_not_approved")
        self.assertEqual(self.api.sent_payloads, [])

    async def test_upstream_auth_and_server_errors_are_sanitized(self) -> None:
        self.api.status_overrides["/integrations/external/whatsapp/agents/"] = 401
        result = await self._run_with_configuration(KippsWhatsAppClient().list_agents())
        self.assertEqual(result["status"], "authentication_failed")
        self.assertNotIn("data", result)

        self.api.status_overrides["/integrations/external/whatsapp/agents/"] = 502
        result = await self._run_with_configuration(KippsWhatsAppClient().list_agents())
        self.assertEqual(result["status"], "api_error")
        self.assertEqual(result["http_status_code"], 502)
        self.assertNotIn("private upstream error", str(result))

    async def test_conversation_lookup_uses_search_and_redacts_credentials(self) -> None:
        result = await self._run_with_configuration(
            KippsWhatsAppClient().get_conversations(
                phone=SYNTHETIC_PHONE,
                agent=AGENT_ID,
                page=2,
                page_size=20,
            )
        )

        self.assertEqual(result["status"], "ok")
        self.assertEqual(
            result["data"]["results"][0]["access_token"],
            "[redacted]",
        )
        request = self.api.requests[0]
        self.assertEqual(request.url.params["search"], SYNTHETIC_PHONE)
        self.assertEqual(request.url.params["agent"], AGENT_ID)
        self.assertEqual(request.url.params["page"], "2")
        self.assertNotIn("private-response-token", str(result))

    async def test_logs_do_not_include_credentials_or_recipient(self) -> None:
        with self.assertLogs("uvicorn.error", level="INFO") as captured:
            await self._run_with_configuration(
                KippsWhatsAppClient().list_agents()
            )

        log_text = "\n".join(captured.output)
        self.assertNotIn("mock-api-key", log_text)
        self.assertNotIn(SYNTHETIC_PHONE, log_text)
        self.assertNotIn("private-response-token", log_text)

    def test_request_rejects_non_e164_recipient(self) -> None:
        with self.assertRaises(ValueError):
            WhatsAppTemplateSend(
                agent_uuid=AGENT_ID,
                to="555-1234",
                template_name="admission_brochure",
            )


if __name__ == "__main__":
    unittest.main()
