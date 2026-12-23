import httpx

from backend.config import KIPPS_API_KEY, KIPPS_BASE_URL


TEST_CONNECTION_PATH = "/api/v1/contacts/custom-fields/"


def _authorization_value() -> str | None:
    if not KIPPS_API_KEY:
        return None
    if KIPPS_API_KEY.startswith("Api-Key "):
        return KIPPS_API_KEY
    return f"Api-Key {KIPPS_API_KEY}"


def kipps_headers() -> dict[str, str]:
    authorization = _authorization_value()
    if authorization is None:
        return {}
    return {"Authorization": authorization}


async def test_kipps_connection() -> dict:
    if not KIPPS_API_KEY or not KIPPS_BASE_URL:
        return {
            "status": "configuration_error",
            "http_status_code": None,
        }

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(
                f"{KIPPS_BASE_URL}{TEST_CONNECTION_PATH}",
                headers=kipps_headers(),
            )
    except httpx.TimeoutException:
        return {
            "status": "timeout",
            "http_status_code": None,
        }
    except httpx.RequestError:
        return {
            "status": "connection_error",
            "http_status_code": None,
        }

    if response.status_code in (401, 403):
        return {
            "status": "authentication_failed",
            "http_status_code": response.status_code,
        }

    if 200 <= response.status_code < 300:
        return {
            "status": "connected",
            "http_status_code": response.status_code,
        }

    return {
        "status": "http_error",
        "http_status_code": response.status_code,
    }