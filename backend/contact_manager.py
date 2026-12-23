import logging
import re

import httpx

from backend.config import KIPPS_API_KEY, KIPPS_BASE_URL
from backend.kipps_api import kipps_headers


logger = logging.getLogger("uvicorn.error")

CONTACTS_PATH = "/api/v1/contacts/contacts/"
CUSTOM_FIELDS_PATH = "/api/v1/contacts/custom-fields/"
TAGS_PATH = "/api/v1/contacts/tags/"
ADMISSION_CUSTOM_FIELDS = (
    "Course",
    "City",
    "Intake",
    "Lead Status",
    "Lead Temperature",
)
ADMISSION_TAGS = ("Website Enquiry", "B.Tech", "New Admission Lead")


def build_website_admission_tags(course: str) -> tuple[str, ...]:
    normalized_course = re.sub(r"[\s._-]", "", course.casefold())
    tags = ["Website Enquiry"]
    if "btech" in normalized_course:
        tags.append("B.Tech")
    tags.append("New Admission Lead")
    return tuple(tags)


def build_contact_payload(
    *,
    first_name: str,
    last_name: str,
    phone: str,
    email: str,
    course: str,
    city: str,
    intake: str,
) -> dict:
    return {
        "first_name": first_name,
        "last_name": last_name,
        "phone_number": phone,
        "email": email,
        "custom_fields": {
            "Course": course,
            "City": city,
            "Intake": intake,
        },
        "source": "MANUAL",
    }


def _is_duplicate(response: httpx.Response) -> bool:
    if response.status_code == 409:
        return True
    if response.status_code != 400:
        return False

    try:
        error_text = str(response.json()).casefold()
    except ValueError:
        error_text = response.text.casefold()
    return "duplicate" in error_text or "already exists" in error_text


async def create_contact(**contact: str) -> dict[str, int | str | None]:
    if not KIPPS_API_KEY or not KIPPS_BASE_URL:
        return {"status": "configuration_error", "http_status_code": None}

    payload = build_contact_payload(**contact)
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                f"{KIPPS_BASE_URL}{CONTACTS_PATH}",
                headers=kipps_headers(),
                json=payload,
            )
    except httpx.TimeoutException:
        return {"status": "timeout", "http_status_code": None}
    except httpx.RequestError:
        return {"status": "connection_error", "http_status_code": None}

    if response.status_code == 201:
        return {"status": "created", "http_status_code": response.status_code}
    if response.status_code == 200:
        return {"status": "already_exists", "http_status_code": response.status_code}
    if response.status_code in (401, 403):
        return {
            "status": "authentication_failed",
            "http_status_code": response.status_code,
        }
    if _is_duplicate(response):
        return {"status": "duplicate", "http_status_code": response.status_code}
    if response.status_code in (400, 422):
        return {
            "status": "upstream_validation_error",
            "http_status_code": response.status_code,
        }
    return {"status": "api_error", "http_status_code": response.status_code}


def _failure_status(response: httpx.Response) -> str:
    if response.status_code in (401, 403):
        return "authentication_failed"
    if response.status_code in (400, 422):
        return "upstream_validation_error"
    return "api_error"


def normalize_phone_number(phone: str) -> str:
    stripped = phone.strip()
    digits = re.sub(r"[^0-9]", "", stripped)
    if stripped.startswith("00"):
        digits = digits[2:]
    return digits


def mask_dashboard_phone(phone: object) -> str:
    value = "" if phone is None else str(phone).strip()
    digits = re.sub(r"\D", "", value)
    if not digits:
        return "••••"
    if len(digits) <= 4:
        return "•••" + digits
    return "•••" + digits[-4:]


async def get_admission_contacts(limit: int = 100) -> dict[str, object]:
    if not KIPPS_API_KEY or not KIPPS_BASE_URL:
        return {
            "status": "configuration_error",
            "http_status_code": None,
            "contacts": [],
        }
    if limit <= 0:
        limit = 100

    try:
        async with httpx.AsyncClient(
            timeout=10.0,
            headers=kipps_headers(),
        ) as client:
            response = await client.get(
                f"{KIPPS_BASE_URL}{CONTACTS_PATH}",
                params={"page_size": limit},
            )
    except httpx.TimeoutException:
        return {
            "status": "timeout",
            "http_status_code": None,
            "contacts": [],
        }
    except httpx.RequestError:
        return {
            "status": "connection_error",
            "http_status_code": None,
            "contacts": [],
        }

    if response.status_code in (401, 403):
        return {
            "status": "authentication_failed",
            "http_status_code": response.status_code,
            "contacts": [],
        }
    if not response.is_success:
        return {
            "status": _failure_status(response),
            "http_status_code": response.status_code,
            "contacts": [],
        }

    try:
        data = response.json()
    except ValueError:
        return {
            "status": "invalid_api_response",
            "http_status_code": response.status_code,
            "contacts": [],
        }

    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        return {
            "status": "invalid_api_response",
            "http_status_code": response.status_code,
            "contacts": [],
        }

    admission_contacts: list[dict[str, object]] = []
    for contact in results:
        if not isinstance(contact, dict):
            continue

        tags = contact.get("tags") or []
        tag_names: list[str] = []
        if isinstance(tags, list):
            for tag in tags:
                tag_name = tag.get("name") if isinstance(tag, dict) else tag
                if isinstance(tag_name, str):
                    tag_names.append(tag_name)

        normalized_tag_names = {
            tag_name.strip().casefold()
            for tag_name in tag_names
            if tag_name.strip()
        }
        if not {
            "website enquiry",
            "new admission lead",
        }.intersection(normalized_tag_names):
            continue

        custom_fields = contact.get("custom_fields")
        if not isinstance(custom_fields, dict):
            custom_fields = {}

        first_name = contact.get("first_name")
        last_name = contact.get("last_name")
        name_parts = [
            name.strip()
            for name in (first_name, last_name)
            if isinstance(name, str) and name.strip()
        ]
        student_name = " ".join(name_parts) if name_parts else "Unknown"

        temperature = custom_fields.get("Lead Temperature")
        if not isinstance(temperature, str) or not temperature.strip():
            lead_temperature = "UNCLASSIFIED"
        else:
            normalized_temperature = temperature.strip().upper()
            lead_temperature = (
                normalized_temperature
                if normalized_temperature in {"HOT", "WARM", "COLD"}
                else "UNCLASSIFIED"
            )

        lead_status = custom_fields.get("Lead Status")
        if not isinstance(lead_status, str):
            lead_status = None

        phone = contact.get("phone_number")
        admission_contacts.append({
            "student_name": student_name,
            "phone": mask_dashboard_phone(phone),
            "course": (
                custom_fields.get("Course")
                if isinstance(custom_fields.get("Course"), str)
                else None
            ),
            "city": (
                custom_fields.get("City")
                if isinstance(custom_fields.get("City"), str)
                else None
            ),
            "intake": (
                custom_fields.get("Intake")
                if isinstance(custom_fields.get("Intake"), str)
                else None
            ),
            "lead_temperature": lead_temperature,
            "lead_status": lead_status,
            "tags": tag_names,
        })

    return {
        "status": "ok",
        "http_status_code": response.status_code,
        "contacts": admission_contacts,
        "retrieved_count": len(results),
        "admission_count": len(admission_contacts),
    }


async def get_contact_lead_status(phone: str) -> dict[str, object]:
    if not KIPPS_API_KEY or not KIPPS_BASE_URL:
        return {"status": "configuration_error", "http_status_code": None}

    normalized_phone = normalize_phone_number(phone)
    if not normalized_phone:
        return {"status": "invalid_phone", "http_status_code": 422}

    try:
        async with httpx.AsyncClient(
            timeout=10.0,
            headers=kipps_headers(),
        ) as client:
            search_response = await client.get(
                f"{KIPPS_BASE_URL}{CONTACTS_PATH}",
                params={"search": normalized_phone, "page_size": 100},
            )
            if not search_response.is_success:
                return {
                    "status": _failure_status(search_response),
                    "http_status_code": search_response.status_code,
                }

            try:
                search_data = search_response.json()
            except ValueError:
                return {"status": "invalid_api_response", "http_status_code": 200}
            results = search_data.get("results") if isinstance(search_data, dict) else None
            if not isinstance(results, list):
                return {"status": "invalid_api_response", "http_status_code": 200}

            matches = [
                contact
                for contact in results
                if isinstance(contact, dict)
                and normalize_phone_number(str(contact.get("phone_number", "")))
                == normalized_phone
            ]
            if not matches:
                return {"status": "contact_not_found", "http_status_code": 404}
            if len(matches) != 1 or not isinstance(matches[0].get("id"), str):
                return {"status": "contact_not_unique", "http_status_code": 409}

            detail_response = await client.get(
                f"{KIPPS_BASE_URL}{CONTACTS_PATH}{matches[0]['id']}/"
            )
            if not detail_response.is_success:
                return {
                    "status": _failure_status(detail_response),
                    "http_status_code": detail_response.status_code,
                }
            try:
                contact = detail_response.json()
            except ValueError:
                return {"status": "invalid_api_response", "http_status_code": 200}
            if (
                not isinstance(contact, dict)
                or normalize_phone_number(str(contact.get("phone_number", "")))
                != normalized_phone
            ):
                return {"status": "contact_identity_mismatch", "http_status_code": 409}

            custom_fields = contact.get("custom_fields")
            if not isinstance(custom_fields, dict):
                return {"status": "invalid_api_response", "http_status_code": 200}
            lead_status = custom_fields.get("Lead Status")
            if lead_status is not None and not isinstance(lead_status, str):
                return {"status": "invalid_api_response", "http_status_code": 200}
            return {
                "status": "found",
                "lead_status": lead_status,
                "http_status_code": 200,
            }
    except httpx.TimeoutException:
        return {"status": "timeout", "http_status_code": None}
    except httpx.RequestError:
        return {"status": "connection_error", "http_status_code": None}


async def _ensure_entities(
    client: httpx.AsyncClient,
    path: str,
    names: tuple[str, ...],
    entity_type: str | None = None,
) -> tuple[set[str], dict[str, int | str | None] | None]:
    response = await client.get(f"{KIPPS_BASE_URL}{path}")
    if not response.is_success:
        return set(), {
            "status": _failure_status(response),
            "http_status_code": response.status_code,
        }

    existing_entities = response.json()
    if not isinstance(existing_entities, list) or not all(
        isinstance(entity, dict) and isinstance(entity.get("name"), str)
        for entity in existing_entities
    ):
        return set(), {"status": "invalid_api_response", "http_status_code": 200}

    existing_names = {entity["name"].casefold() for entity in existing_entities}
    created_names: set[str] = set()
    for name in names:
        if name.casefold() in existing_names:
            continue

        payload = {"name": name}
        if entity_type is not None:
            payload["type"] = entity_type
        response = await client.post(f"{KIPPS_BASE_URL}{path}", json=payload)
        if response.status_code in (200, 201):
            existing_names.add(name.casefold())
            created_names.add(name)
            continue

        if response.status_code in (400, 409):
            refresh = await client.get(f"{KIPPS_BASE_URL}{path}")
            if refresh.is_success and isinstance(refresh.json(), list):
                refreshed_names = {
                    entity.get("name", "").casefold()
                    for entity in refresh.json()
                    if isinstance(entity, dict) and isinstance(entity.get("name"), str)
                }
                if name.casefold() in refreshed_names:
                    existing_names.add(name.casefold())
                    continue

        return created_names, {
            "status": _failure_status(response),
            "http_status_code": response.status_code,
        }

    return created_names, None


async def update_admission_contact(
    *,
    phone: str,
    course: str | None = None,
    city: str | None = None,
    intake: str | None = None,
    lead_status: str | None = None,
    lead_temperature: str | None = None,
    ensure_entities: bool = True,
    preserve_tags: bool = False,
    admission_tags: tuple[str, ...] | None = None,
    request_id: str | None = None,
) -> dict[str, object]:
    if not KIPPS_API_KEY or not KIPPS_BASE_URL:
        return {"status": "configuration_error", "http_status_code": None}

    normalized_phone = normalize_phone_number(phone)
    if not normalized_phone:
        return {"status": "invalid_phone", "http_status_code": 422}

    try:
        async with httpx.AsyncClient(
            timeout=10.0,
            headers=kipps_headers(),
        ) as client:
            fields_created: set[str] = set()
            tags_created: set[str] = set()
            effective_tags = (
                ADMISSION_TAGS
                if admission_tags is None
                else admission_tags
            )
            if ensure_entities:
                fields_created, failure = await _ensure_entities(
                    client,
                    CUSTOM_FIELDS_PATH,
                    ADMISSION_CUSTOM_FIELDS,
                    entity_type="text",
                )
                if failure:
                    return {**failure, "custom_fields_created": sorted(fields_created)}

            if ensure_entities and not preserve_tags:
                tags_created, failure = await _ensure_entities(
                    client,
                    TAGS_PATH,
                    effective_tags,
                )
                if failure:
                    return {
                        **failure,
                        "custom_fields_created": sorted(fields_created),
                        "tags_created": sorted(tags_created),
                    }

            logger.info("Kipps contact lookup started; request_id=%s", request_id)
            search_response = await client.get(
                f"{KIPPS_BASE_URL}{CONTACTS_PATH}",
                params={"search": normalized_phone, "page_size": 100},
            )
            if not search_response.is_success:
                return {
                    "status": _failure_status(search_response),
                    "http_status_code": search_response.status_code,
                }

            search_data = search_response.json()
            results = search_data.get("results") if isinstance(search_data, dict) else None
            if not isinstance(results, list):
                return {"status": "invalid_api_response", "http_status_code": 200}

            matches = [
                contact
                for contact in results
                if isinstance(contact, dict)
                and normalize_phone_number(str(contact.get("phone_number", "")))
                == normalized_phone
            ]
            logger.info(
                "Kipps contact lookup completed; request_id=%s exact_matches=%d",
                request_id,
                len(matches),
            )
            if not matches:
                return {
                    "status": "contact_not_found",
                    "http_status_code": 404,
                    "custom_fields_created": sorted(fields_created),
                    "tags_created": sorted(tags_created),
                }
            if len(matches) != 1 or not isinstance(matches[0].get("id"), str):
                return {
                    "status": "contact_not_unique",
                    "http_status_code": 409,
                    "custom_fields_created": sorted(fields_created),
                    "tags_created": sorted(tags_created),
                }

            contact = matches[0]
            contact_id = contact["id"]
            detail_response = await client.get(
                f"{KIPPS_BASE_URL}{CONTACTS_PATH}{contact_id}/"
            )
            if not detail_response.is_success:
                return {
                    "status": _failure_status(detail_response),
                    "http_status_code": detail_response.status_code,
                }
            verified_contact = detail_response.json()
            if (
                not isinstance(verified_contact, dict)
                or normalize_phone_number(
                    str(verified_contact.get("phone_number", ""))
                )
                != normalized_phone
            ):
                logger.warning(
                    "Kipps contact identity verification failed; request_id=%s",
                    request_id,
                )
                return {"status": "contact_identity_mismatch", "http_status_code": 409}
            contact = verified_contact

            existing_fields = contact.get("custom_fields") or {}
            if not isinstance(existing_fields, dict):
                return {"status": "invalid_api_response", "http_status_code": 200}

            requested_field_values = {
                name: value
                for name, value in {
                    "Course": course,
                    "City": city,
                    "Intake": intake,
                    "Lead Status": lead_status,
                    "Lead Temperature": lead_temperature,
                }.items()
                if value is not None
            }
            if not requested_field_values:
                return {"status": "no_fields_to_update", "http_status_code": 422}
            field_values = {**existing_fields, **requested_field_values}
            update_payload = {"custom_fields": field_values}
            tags_before_update: set[str] = set()
            if not preserve_tags:
                existing_tags = contact.get("tags") or []
                if not isinstance(existing_tags, list):
                    return {"status": "invalid_api_response", "http_status_code": 200}
                tag_names: list[str] = []
                existing_tag_names_by_casefold: set[str] = set()
                for tag in existing_tags:
                    tag_name = tag.get("name") if isinstance(tag, dict) else tag
                    if not isinstance(tag_name, str):
                        return {"status": "invalid_api_response", "http_status_code": 200}
                    normalized_tag_name = tag_name.casefold()
                    if normalized_tag_name not in existing_tag_names_by_casefold:
                        tag_names.append(tag_name)
                        existing_tag_names_by_casefold.add(normalized_tag_name)
                tags_before_update = existing_tag_names_by_casefold.copy()
                for tag_name in effective_tags:
                    if tag_name.casefold() not in existing_tag_names_by_casefold:
                        tag_names.append(tag_name)
                        existing_tag_names_by_casefold.add(tag_name.casefold())
                update_payload["tags"] = tag_names

            logger.info(
                "Patching Kipps qualification fields; request_id=%s fields=%s",
                request_id,
                sorted(requested_field_values),
            )
            update_response = await client.patch(
                f"{KIPPS_BASE_URL}{CONTACTS_PATH}{contact_id}/",
                json=update_payload,
            )
            if not update_response.is_success:
                logger.warning(
                    "Kipps contact update failed; request_id=%s http_status=%d",
                    request_id,
                    update_response.status_code,
                )
                return {
                    "status": _failure_status(update_response),
                    "http_status_code": update_response.status_code,
                    "custom_fields_created": sorted(fields_created),
                    "tags_created": sorted(tags_created),
                }

            verification_response = await client.get(
                f"{KIPPS_BASE_URL}{CONTACTS_PATH}{contact_id}/"
            )
            if not verification_response.is_success:
                logger.warning(
                    "Kipps update verification failed; request_id=%s http_status=%d",
                    request_id,
                    verification_response.status_code,
                )
                return {
                    "status": "verification_failed",
                    "http_status_code": verification_response.status_code,
                }

            updated_contact = verification_response.json()
            if (
                not isinstance(updated_contact, dict)
                or normalize_phone_number(
                    str(updated_contact.get("phone_number", ""))
                )
                != normalized_phone
            ):
                return {
                    "status": "contact_identity_mismatch",
                    "http_status_code": 409,
                }

            if not preserve_tags or admission_tags is not None:
                updated_tags = updated_contact.get("tags") or []
                if not isinstance(updated_tags, list):
                    return {
                        "status": "tag_verification_failed",
                        "http_status_code": update_response.status_code,
                    }
                updated_tag_names: set[str] = set()
                for tag in updated_tags:
                    tag_name = tag.get("name") if isinstance(tag, dict) else tag
                    if isinstance(tag_name, str):
                        updated_tag_names.add(tag_name.casefold())
                missing_tags = [
                    tag_name
                    for tag_name in effective_tags
                    if tag_name.casefold() not in updated_tag_names
                ]
                if missing_tags:
                    return {
                        "status": "tag_verification_failed",
                        "http_status_code": update_response.status_code,
                        "missing_tags": missing_tags,
                    }

            updated_fields = updated_contact.get("custom_fields")
            if not isinstance(updated_fields, dict) or any(
                updated_fields.get(name) != value
                for name, value in requested_field_values.items()
            ):
                logger.warning(
                    "Kipps update values were not confirmed; request_id=%s",
                    request_id,
                )
                return {
                    "status": "update_not_confirmed",
                    "http_status_code": update_response.status_code,
                }

            if any(
                updated_fields.get(name) != value
                for name, value in existing_fields.items()
                if name not in requested_field_values
            ):
                return {
                    "status": "preservation_not_confirmed",
                    "http_status_code": update_response.status_code,
                }

            if preserve_tags:
                if updated_contact.get("tags") != contact.get("tags"):
                    return {
                        "status": "preservation_not_confirmed",
                        "http_status_code": update_response.status_code,
                    }

            logger.info(
                "Kipps contact update verified; request_id=%s http_status=%d",
                request_id,
                update_response.status_code,
            )
            return {
                "status": "updated",
                "http_status_code": update_response.status_code,
                "custom_fields_created": sorted(fields_created),
                "tags_created": sorted(tags_created),
                "tags_added": [] if preserve_tags else [
                    tag
                    for tag in effective_tags
                    if tag.casefold() not in tags_before_update
                ],
            }
    except httpx.TimeoutException:
        logger.warning("Kipps request timed out; request_id=%s", request_id)
        return {"status": "timeout", "http_status_code": None}
    except httpx.RequestError:
        logger.warning("Kipps connection failed; request_id=%s", request_id)
        return {"status": "connection_error", "http_status_code": None}
