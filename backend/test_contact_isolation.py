import copy
import json
import unittest
from unittest.mock import Mock, patch

import httpx
from fastapi import HTTPException

from backend import contact_manager
from backend.lead_qualifier import LeadQualificationInput
from backend.main import qualify_student_lead


_RealAsyncClient = httpx.AsyncClient
_CONTACTS_PATH = "/api/v1/contacts/contacts/"


class MockKippsAPI:
    def __init__(self) -> None:
        self.contacts = {
            "aarav-contact": {
                "id": "aarav-contact",
                "first_name": "Aarav",
                "last_name": "Sharma",
                "phone_number": "+919000000001",
                "custom_fields": {
                    "Course": "B.Tech Computer Science",
                    "City": "Jaipur",
                    "Intake": "2027",
                    "Lead Temperature": "WARM",
                    "Lead Status": "Follow Up Warm",
                    "Parent Contact": "Preserve this value",
                },
                "tags": [{"name": "Aarav Existing Tag"}],
            },
            "sample2-contact": {
                "id": "sample2-contact",
                "first_name": "Sample2",
                "last_name": "Student - 23",
                "phone_number": "+15555550123",
                "custom_fields": {
                    "Course": "Computer Science",
                    "City": "Jaipur",
                    "Intake": "2027",
                    "Lead Temperature": "WARM",
                    "Lead Status": "Follow Up Warm",
                    "Parent Contact": "Preserve Sample2 value",
                },
                "tags": [{"name": "Sample2 Existing Tag"}],
            },
            "sample1-contact": {
                "id": "sample1-contact",
                "first_name": "Sample1",
                "last_name": "Student - 24",
                "phone_number": "+15555550124",
                "custom_fields": {
                    "Course": "Computer Science",
                    "City": "Jaipur",
                    "Intake": "2027",
                    "Lead Temperature": "WARM",
                    "Lead Status": "Follow Up Warm",
                    "Parent Contact": "Preserve Sample1 value",
                },
                "tags": [{"name": "Sample1 Existing Tag"}],
            },
        }
        self.requests: list[tuple[str, str]] = []
        self.patch_targets: list[str] = []
        self.patch_payloads: list[dict] = []
        self.ignore_custom_field_patch = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path))
        if request.method == "POST":
            raise AssertionError("Qualification must not create contacts or definitions")

        if request.method == "GET" and request.url.path == _CONTACTS_PATH:
            search = request.url.params.get("search", "")
            matches = [
                contact
                for contact in self.contacts.values()
                if contact_manager.normalize_phone_number(contact["phone_number"])
                == search
            ]
            return httpx.Response(
                200,
                json={"count": len(matches), "results": matches},
                request=request,
            )

        segments = [segment for segment in request.url.path.split("/") if segment]
        contact_id = segments[-1] if segments else ""
        if contact_id not in self.contacts:
            return httpx.Response(404, json={"detail": "Not found"}, request=request)

        if request.method == "GET":
            return httpx.Response(
                200,
                json=self.contacts[contact_id],
                request=request,
            )

        if request.method == "PATCH":
            payload = json.loads(request.content)
            self.patch_targets.append(contact_id)
            self.patch_payloads.append(payload)
            if not self.ignore_custom_field_patch:
                self.contacts[contact_id]["custom_fields"].update(
                    payload["custom_fields"]
                )
            if "tags" in payload:
                self.contacts[contact_id]["tags"] = payload["tags"]
            return httpx.Response(200, json=self.contacts[contact_id], request=request)

        return httpx.Response(405, request=request)

    def make_client(self, *args, **kwargs) -> httpx.AsyncClient:
        return _RealAsyncClient(
            *args,
            transport=httpx.MockTransport(self.handle),
            **kwargs,
        )


class ContactIsolationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.api = MockKippsAPI()
        self.followup_scheduler = Mock(
            return_value={"status": "scheduled", "created_count": 1, "followups": []}
        )

    def _mock_client(self):
        return patch(
            "backend.contact_manager.httpx.AsyncClient",
            side_effect=self.api.make_client,
        )

    async def _submit(self, responses: LeadQualificationInput):
        with (
            patch.object(contact_manager, "KIPPS_BASE_URL", "https://kipps.test"),
            patch.object(contact_manager, "KIPPS_API_KEY", "mock-key"),
            patch.object(
                contact_manager,
                "kipps_headers",
                return_value={"Authorization": "Api-Key mock-key"},
            ),
            patch(
                "backend.main.follow_up_service.generate_for_lead",
                new=self.followup_scheduler,
            ),
            self._mock_client(),
        ):
            return await qualify_student_lead(responses)

    async def _qualify(
        self,
        phone: str,
        statement: str,
        timeline: str | None,
    ):
        responses = LeadQualificationInput(
            phone=phone,
            interested_course="B.Tech CSE",
            preferred_city="Jaipur",
            admission_intake="2027",
            annual_budget="200000 INR",
            admission_timeline=timeline,
            questions_or_concerns=statement,
        )
        return await self._submit(responses)

    async def test_qualifying_aarav_updates_only_aarav(self) -> None:
        other_contacts_before = {
            contact_id: copy.deepcopy(self.api.contacts[contact_id])
            for contact_id in ("sample2-contact", "sample1-contact")
        }
        result = await self._qualify(
            "+919000000001",
            "I am very interested in B.Tech CSE. I want to apply as soon as "
            "possible and start my admission process.",
            "As soon as possible",
        )

        self.assertEqual(result.lead_temperature, "HOT")
        self.assertEqual(result.lead_status, "Qualified")
        self.assertEqual(self.api.patch_targets, ["aarav-contact"])
        self.assertEqual(
            self.api.contacts["aarav-contact"]["custom_fields"]["Lead Temperature"],
            "HOT",
        )
        self.assertEqual(
            self.api.contacts["aarav-contact"]["custom_fields"]["Lead Status"],
            "Qualified",
        )
        for contact_id, before in other_contacts_before.items():
            self.assertEqual(self.api.contacts[contact_id], before)
        self.followup_scheduler.assert_called_once_with(
            phone="+919000000001",
            lead_temperature="HOT",
            lead_status="Qualified",
        )

    async def test_qualifying_sample2_updates_only_sample2(self) -> None:
        other_contacts_before = {
            contact_id: copy.deepcopy(self.api.contacts[contact_id])
            for contact_id in ("aarav-contact", "sample1-contact")
        }
        result = await self._qualify(
            "+15555550123",
            "I am interested but want to compare colleges and understand the "
            "fees before deciding.",
            None,
        )

        self.assertEqual(result.lead_temperature, "WARM")
        self.assertEqual(result.lead_status, "Follow Up Warm")
        self.assertEqual(self.api.patch_targets, ["sample2-contact"])
        self.assertEqual(
            self.api.contacts["sample2-contact"]["custom_fields"]["Lead Temperature"],
            "WARM",
        )
        self.assertEqual(
            self.api.contacts["sample2-contact"]["custom_fields"]["Lead Status"],
            "Follow Up Warm",
        )
        for contact_id, before in other_contacts_before.items():
            self.assertEqual(self.api.contacts[contact_id], before)

    async def test_qualifying_sample1_updates_only_sample1(self) -> None:
        other_contacts_before = {
            contact_id: copy.deepcopy(self.api.contacts[contact_id])
            for contact_id in ("aarav-contact", "sample2-contact")
        }
        result = await self._qualify(
            "+15555550124",
            "I am just exploring options. I do not plan to apply for admission "
            "currently and have no intention of enrolling at this time.",
            None,
        )

        self.assertEqual(result.lead_temperature, "COLD")
        self.assertEqual(result.lead_status, "Low Intent")
        self.assertEqual(self.api.patch_targets, ["sample1-contact"])
        self.assertEqual(
            self.api.contacts["sample1-contact"]["custom_fields"]["Lead Temperature"],
            "COLD",
        )
        self.assertEqual(
            self.api.contacts["sample1-contact"]["custom_fields"]["Lead Status"],
            "Low Intent",
        )
        for contact_id, before in other_contacts_before.items():
            self.assertEqual(self.api.contacts[contact_id], before)

    async def test_unknown_phone_returns_404_without_updating_contacts(self) -> None:
        contacts_before = copy.deepcopy(self.api.contacts)
        with self.assertRaises(HTTPException) as raised:
            await self._qualify(
                "+15555559999",
                "I want to apply as soon as possible.",
                "As soon as possible",
            )

        self.assertEqual(raised.exception.status_code, 404)
        self.assertEqual(self.api.patch_targets, [])
        self.assertEqual(self.api.contacts, contacts_before)

    async def test_invalid_phone_does_not_make_kipps_requests(self) -> None:
        with self.assertRaises(HTTPException) as raised:
            await self._qualify(
                "not-a-phone",
                "I want to apply as soon as possible.",
                "As soon as possible",
            )

        self.assertEqual(raised.exception.status_code, 422)
        self.assertEqual(self.api.requests, [])
        self.assertEqual(self.api.patch_targets, [])

    async def test_worker_crm_status_lookup_uses_exact_read_only_contact(self) -> None:
        with (
            patch.object(contact_manager, "KIPPS_BASE_URL", "https://kipps.test"),
            patch.object(contact_manager, "KIPPS_API_KEY", "mock-key"),
            patch.object(
                contact_manager,
                "kipps_headers",
                return_value={"Authorization": "Api-Key mock-key"},
            ),
            self._mock_client(),
        ):
            result = await contact_manager.get_contact_lead_status(
                "+919000000001"
            )

        self.assertEqual(result["status"], "found")
        self.assertEqual(result["lead_status"], "Follow Up Warm")
        self.assertEqual(self.api.patch_targets, [])
        self.assertFalse(any(method == "POST" for method, _ in self.api.requests))

    async def test_patch_success_without_persisted_values_is_not_reported_as_success(self) -> None:
        self.api.ignore_custom_field_patch = True

        with self.assertRaises(HTTPException) as raised:
            await self._qualify(
                "+919000000001",
                "I want to apply as soon as possible.",
                "As soon as possible",
            )

        self.assertEqual(raised.exception.status_code, 502)
        self.assertEqual(self.api.patch_targets, ["aarav-contact"])
        self.assertEqual(
            self.api.contacts["aarav-contact"]["custom_fields"]["Lead Temperature"],
            "WARM",
        )

    async def test_insufficient_intent_does_not_update_contact(self) -> None:
        responses = LeadQualificationInput(
            phone="+919000000001",
            interested_course="Computer Science",
            preferred_city="Jaipur",
            admission_intake="2027",
            annual_budget="200000 INR",
        )

        with self.assertRaises(HTTPException) as raised:
            await self._submit(responses)

        self.assertEqual(raised.exception.status_code, 422)
        self.assertEqual(
            raised.exception.detail["status"],
            "insufficient_information",
        )
        self.assertEqual(self.api.requests, [])
        self.assertEqual(self.api.patch_targets, [])

    async def test_existing_tags_and_unrelated_fields_are_preserved(self) -> None:
        before = copy.deepcopy(self.api.contacts["aarav-contact"])
        await self._qualify(
            "+919000000001",
            "I want to apply as soon as possible.",
            "As soon as possible",
        )

        after = self.api.contacts["aarav-contact"]
        self.assertEqual(after["tags"], before["tags"])
        for field_name, value in before["custom_fields"].items():
            if field_name not in {"Lead Temperature", "Lead Status"}:
                self.assertEqual(after["custom_fields"][field_name], value)
        self.assertEqual(
            set(self.api.patch_payloads[0]),
            {"custom_fields"},
        )

    async def test_phone_and_credentials_are_not_written_to_diagnostic_logs(self) -> None:
        with self.assertLogs("uvicorn.error", level="INFO") as captured:
            await self._qualify(
                "+919000000001",
                "I want to apply as soon as possible.",
                "As soon as possible",
            )

        diagnostic_text = "\n".join(captured.output)
        self.assertNotIn("+919000000001", diagnostic_text)
        self.assertNotIn("mock-key", diagnostic_text)
        self.assertNotIn("aarav-contact", diagnostic_text)


if __name__ == "__main__":
    unittest.main()
