import copy
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi import HTTPException

from backend import contact_manager, main
from backend.lead_qualifier import LeadQualificationInput
from backend.main import (
    LeadTaggingRetryRequest,
    StudentEnquiry,
    create_student_lead,
    qualify_student_lead,
    retry_lead_tagging,
)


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
        self.ignore_tag_patch = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path))
        if request.method == "POST":
            raise AssertionError("Qualification must not create contacts or definitions")

        if request.method == "GET" and request.url.path == _CONTACTS_PATH:
            search = request.url.params.get("search", "")
            if search:
                matches = [
                    contact
                    for contact in self.contacts.values()
                    if contact_manager.normalize_phone_number(contact["phone_number"])
                    == search
                ]
            else:
                matches = list(self.contacts.values())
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
                if not self.ignore_tag_patch:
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

    async def test_admission_contact_analytics_extracts_masked_real_fields(self) -> None:
        self.api.contacts["aarav-contact"]["tags"] = [
            {"name": "Website Enquiry"},
            {"name": "Aarav Existing Tag"},
        ]
        self.api.contacts["aarav-contact"]["custom_fields"]["Lead Temperature"] = "HOT"
        self.api.contacts["aarav-contact"]["custom_fields"]["Lead Status"] = "Qualified"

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
            result = await contact_manager.get_admission_contacts(limit=100)

        self.assertEqual(result["status"], "ok")
        aarav = next(
            contact
            for contact in result["contacts"]
            if contact["student_name"] == "Aarav Sharma"
        )
        self.assertEqual(aarav["phone"], "•••0001")
        self.assertEqual(aarav["course"], "B.Tech Computer Science")
        self.assertEqual(aarav["city"], "Jaipur")
        self.assertEqual(aarav["intake"], "2027")
        self.assertEqual(aarav["lead_temperature"], "HOT")
        self.assertEqual(aarav["lead_status"], "Qualified")
        self.assertIn("Aarav Existing Tag", aarav["tags"])
        self.assertIn("Website Enquiry", aarav["tags"])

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

    async def test_dynamic_btech_tags_preserve_unrelated_tags(self) -> None:
        effective_tags = contact_manager.build_website_admission_tags(
            "B.Tech Computer Science"
        )
        with (
            patch.object(contact_manager, "KIPPS_BASE_URL", "https://kipps.test"),
            patch.object(contact_manager, "KIPPS_API_KEY", "mock-key"),
            patch.object(
                contact_manager,
                "_ensure_entities",
                new=AsyncMock(return_value=(set(), None)),
            ),
            self._mock_client(),
        ):
            result = await contact_manager.update_admission_contact(
                phone="+919000000001",
                course="B.Tech Computer Science",
                city="Jaipur",
                intake="2027",
                admission_tags=effective_tags,
            )

        self.assertEqual(result["status"], "updated")
        tags = {
            (tag["name"] if isinstance(tag, dict) else tag).casefold()
            for tag in self.api.contacts["aarav-contact"]["tags"]
        }
        self.assertIn("website enquiry", tags)
        self.assertIn("b.tech", tags)
        self.assertIn("new admission lead", tags)
        self.assertIn("aarav existing tag", tags)
        updated = self.api.contacts["aarav-contact"]["custom_fields"]
        self.assertEqual(updated["Course"], "B.Tech Computer Science")
        self.assertEqual(updated["City"], "Jaipur")
        self.assertEqual(updated["Intake"], "2027")

    async def test_tags_added_reports_only_new_admission_tags(self) -> None:
        self.api.contacts["aarav-contact"]["tags"] = [
            {"name": "Website Enquiry"},
            {"name": "Aarav Existing Tag"},
        ]
        effective_tags = (
            "website enquiry",
            "B.Tech",
            "New Admission Lead",
        )

        with (
            patch.object(contact_manager, "KIPPS_BASE_URL", "https://kipps.test"),
            patch.object(contact_manager, "KIPPS_API_KEY", "mock-key"),
            patch.object(
                contact_manager,
                "_ensure_entities",
                new=AsyncMock(return_value=(set(), None)),
            ),
            self._mock_client(),
        ):
            result = await contact_manager.update_admission_contact(
                phone="+919000000001",
                course="B.Tech Computer Science",
                city="Jaipur",
                intake="2027",
                admission_tags=effective_tags,
            )

        self.assertEqual(result["status"], "updated")
        self.assertEqual(
            {tag.casefold() for tag in result["tags_added"]},
            {"b.tech", "new admission lead"},
        )

        tags = {
            (tag["name"] if isinstance(tag, dict) else tag).casefold()
            for tag in self.api.contacts["aarav-contact"]["tags"]
        }
        self.assertIn("website enquiry", tags)
        self.assertIn("aarav existing tag", tags)
        self.assertIn("b.tech", tags)
        self.assertIn("new admission lead", tags)

    async def test_preserve_tags_true_keeps_tags_unchanged(self) -> None:
        before_tags = copy.deepcopy(self.api.contacts["aarav-contact"]["tags"])
        with (
            patch.object(contact_manager, "KIPPS_BASE_URL", "https://kipps.test"),
            patch.object(contact_manager, "KIPPS_API_KEY", "mock-key"),
            self._mock_client(),
        ):
            result = await contact_manager.update_admission_contact(
                phone="+919000000001",
                lead_status="Qualified",
                lead_temperature="HOT",
                ensure_entities=False,
                preserve_tags=True,
            )

        self.assertEqual(result["status"], "updated")
        self.assertEqual(
            self.api.contacts["aarav-contact"]["tags"],
            before_tags,
        )
        self.assertEqual(set(self.api.patch_payloads[0]), {"custom_fields"})

    async def test_retry_tagging_rejects_multiple_matching_contacts(self) -> None:
        duplicate_contact = copy.deepcopy(
            self.api.contacts["aarav-contact"]
        )
        duplicate_contact["id"] = "duplicate-aarav-contact"
        duplicate_contact["phone_number"] = "+919000000001"
        self.api.contacts["duplicate-aarav-contact"] = duplicate_contact

        request = LeadTaggingRetryRequest(
            phone="+919000000001",
            course="B.Tech CSE",
            city="Jaipur",
            intake="2027",
        )
        with (
            patch.object(contact_manager, "KIPPS_BASE_URL", "https://kipps.test"),
            patch.object(contact_manager, "KIPPS_API_KEY", "mock-key"),
            patch.object(
                contact_manager,
                "kipps_headers",
                return_value={"Authorization": "Api-Key mock-key"},
            ),
            patch.object(
                contact_manager,
                "_ensure_entities",
                new=AsyncMock(return_value=(set(), None)),
            ),
            self._mock_client(),
        ):
            with self.assertRaises(HTTPException) as raised:
                await retry_lead_tagging(request)

        self.assertEqual(raised.exception.status_code, 409)
        self.assertEqual(self.api.patch_targets, [])

    async def test_retry_tagging_returns_404_for_no_matching_contact(self) -> None:
        request = LeadTaggingRetryRequest(
            phone="+15555559999",
            course="MCA",
            city="Jaipur",
            intake="2027",
        )
        with (
            patch.object(contact_manager, "KIPPS_BASE_URL", "https://kipps.test"),
            patch.object(contact_manager, "KIPPS_API_KEY", "mock-key"),
            patch.object(
                contact_manager,
                "kipps_headers",
                return_value={"Authorization": "Api-Key mock-key"},
            ),
            patch.object(
                contact_manager,
                "_ensure_entities",
                new=AsyncMock(return_value=(set(), None)),
            ),
            self._mock_client(),
        ):
            with self.assertRaises(HTTPException) as raised:
                await retry_lead_tagging(request)

        self.assertEqual(raised.exception.status_code, 404)
        self.assertEqual(self.api.patch_targets, [])

    async def test_dynamic_non_btech_tags_exclude_btech(self) -> None:
        effective_tags = contact_manager.build_website_admission_tags("MCA")
        with (
            patch.object(contact_manager, "KIPPS_BASE_URL", "https://kipps.test"),
            patch.object(contact_manager, "KIPPS_API_KEY", "mock-key"),
            patch.object(
                contact_manager,
                "_ensure_entities",
                new=AsyncMock(return_value=(set(), None)),
            ),
            self._mock_client(),
        ):
            result = await contact_manager.update_admission_contact(
                phone="+15555550123",
                course="MCA",
                city="Jaipur",
                intake="2027",
                admission_tags=effective_tags,
            )

        self.assertEqual(result["status"], "updated")
        tags = {
            (tag["name"] if isinstance(tag, dict) else tag).casefold()
            for tag in self.api.contacts["sample2-contact"]["tags"]
        }
        self.assertIn("website enquiry", tags)
        self.assertIn("new admission lead", tags)
        self.assertNotIn("b.tech", tags)
        self.assertIn("sample2 existing tag", tags)

    async def test_post_patch_tag_verification_requires_requested_tags(self) -> None:
        self.api.ignore_tag_patch = True
        effective_tags = contact_manager.build_website_admission_tags("B.Tech CSE")
        with (
            patch.object(contact_manager, "KIPPS_BASE_URL", "https://kipps.test"),
            patch.object(contact_manager, "KIPPS_API_KEY", "mock-key"),
            patch.object(
                contact_manager,
                "_ensure_entities",
                new=AsyncMock(return_value=(set(), None)),
            ),
            self._mock_client(),
        ):
            result = await contact_manager.update_admission_contact(
                phone="+919000000001",
                course="B.Tech CSE",
                city="Jaipur",
                intake="2027",
                admission_tags=effective_tags,
            )

        self.assertEqual(result["status"], "tag_verification_failed")
        self.assertEqual(
            {tag.casefold() for tag in result["missing_tags"]},
            {"website enquiry", "b.tech", "new admission lead"},
        )

    async def test_create_new_lead_tags_only_after_creation(self) -> None:
        enquiry = StudentEnquiry(
            first_name="Aarav",
            last_name="Sharma",
            phone="+919000000001",
            email="aarav@example.com",
            course="B.Tech CSE",
            city="Jaipur",
            intake="2027",
        )
        create_mock = AsyncMock(
            return_value={"status": "created", "http_status_code": 201}
        )
        update_mock = AsyncMock(
            return_value={
                "status": "updated",
                "http_status_code": 200,
                "tags_added": ["Website Enquiry", "B.Tech", "New Admission Lead"],
            }
        )
        with (
            patch.object(main, "create_contact", new=create_mock),
            patch.object(main, "update_admission_contact", new=update_mock),
        ):
            result = await create_student_lead(enquiry)

        create_mock.assert_awaited_once()
        update_mock.assert_awaited_once()
        self.assertEqual(result["status"], "created")
        self.assertEqual(result["tagging_status"], "verified")
        self.assertFalse(result["campaign_triggered"])

    async def test_create_tagging_failure_is_partial_failure(self) -> None:
        enquiry = StudentEnquiry(
            first_name="Aarav",
            last_name="Sharma",
            phone="+919000000001",
            email="aarav@example.com",
            course="MCA",
            city="Jaipur",
            intake="2027",
        )
        with (
            patch.object(
                main,
                "create_contact",
                new=AsyncMock(
                    return_value={"status": "created", "http_status_code": 201}
                ),
            ),
            patch.object(
                main,
                "update_admission_contact",
                new=AsyncMock(
                    return_value={
                        "status": "tag_verification_failed",
                        "http_status_code": 200,
                        "missing_tags": ["New Admission Lead"],
                    }
                ),
            ),
        ):
            with self.assertRaises(HTTPException) as raised:
                await create_student_lead(enquiry)

        detail = raised.exception.detail
        self.assertEqual(detail["status"], "tagging_failed")
        self.assertTrue(detail["contact_created"])
        self.assertFalse(detail["campaign_triggered"])
        self.assertEqual(detail["reason"], "tag_verification_failed")

    async def test_duplicate_and_already_exists_do_not_tag(self) -> None:
        enquiry = StudentEnquiry(
            first_name="Aarav",
            last_name="Sharma",
            phone="+919000000001",
            email="aarav@example.com",
            course="B.Tech CSE",
            city="Jaipur",
            intake="2027",
        )
        update_mock = AsyncMock()
        already_exists_mock = AsyncMock(
            return_value={"status": "already_exists", "http_status_code": 200}
        )
        with (
            patch.object(main, "create_contact", new=already_exists_mock),
            patch.object(main, "update_admission_contact", new=update_mock),
        ):
            already_exists = await create_student_lead(enquiry)
        self.assertEqual(already_exists.status_code, 200)
        update_mock.assert_not_awaited()

        duplicate_mock = AsyncMock(
            return_value={"status": "duplicate", "http_status_code": 409}
        )
        with (
            patch.object(main, "create_contact", new=duplicate_mock),
            patch.object(main, "update_admission_contact", new=update_mock),
        ):
            with self.assertRaises(HTTPException) as raised:
                await create_student_lead(enquiry)
        self.assertEqual(raised.exception.status_code, 409)
        update_mock.assert_not_awaited()

    async def test_retry_tagging_never_calls_contact_creation(self) -> None:
        create_mock = AsyncMock()
        update_mock = AsyncMock(
            return_value={
                "status": "updated",
                "http_status_code": 200,
                "tags_added": ["New Admission Lead"],
            }
        )
        request = LeadTaggingRetryRequest(
            phone="+919000000001",
            course="B.Tech CSE",
            city="Jaipur",
            intake="2027",
        )
        with (
            patch.object(main, "create_contact", new=create_mock),
            patch.object(main, "update_admission_contact", new=update_mock),
        ):
            result = await retry_lead_tagging(request)

        create_mock.assert_not_awaited()
        update_mock.assert_awaited_once()
        self.assertEqual(result["status"], "tagging_verified")
        self.assertFalse(result["campaign_triggered"])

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
