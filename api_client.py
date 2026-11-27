from json import JSONDecodeError
from typing import Literal, TypeAlias

import httpx
from discord import Interaction
from httpx import Response

from exceptions.api_error import ApiError

JsonType: TypeAlias = dict[str, object] | list[object]
Expected: TypeAlias = Literal["dict", "list"] | None

# 120 s: /ask-llm z reasoningiem potrafi odpowiadać ~30 s; connect krótko, żeby
# niedostępne API zgłaszało się szybko. Interakcja jest deferowana (followup ważny 15 min).
DEFAULT_TIMEOUT = httpx.Timeout(120.0, connect=10.0)


def _get_json(response: Response) -> JsonType | None:
    if response.status_code == 204 or not response.content:
        return None
    try:
        return response.json()
    except JSONDecodeError:
        raise ApiError("JSON decoding error")


def _extract_details(data: JsonType | None) -> str | None:
    if not isinstance(data, dict):
        return None
    detail = data.get("detail")
    if isinstance(detail, list):  # FastAPI HTTPValidationError
        messages = [str(item.get("msg")) for item in detail if isinstance(item, dict) and item.get("msg")]
        return "; ".join(messages) or None
    return str(detail) if detail is not None else None


def _raise_for_status(response: Response, data: JsonType | None) -> None:
    status = response.status_code
    if 200 <= status < 300:
        return

    details = _extract_details(data)
    if status == 400:
        raise ApiError("Invalid input.", status_code=status, details=details)
    if status in (401, 403):
        raise ApiError("Invalid or missing API token. Use `/token_register`.", status_code=status, details=details)
    if status == 404:
        raise ApiError("Not found.", status_code=status, details=details)
    if status == 409:
        raise ApiError("Conflict. If you provided a slug, try another one.", status_code=status, details=details)
    if status == 422:
        raise ApiError("Validation error.", status_code=status, details=details)
    raise ApiError(f"API returned status {status}", status_code=status, details=details)


async def request(
    method: str,
    url: str,
    *,
    json: dict[str, object] | None = None,
    params: dict[str, object] | None = None,
    auth_token: str | None = None,
    expected: Expected = None,
    timeout: httpx.Timeout | float = DEFAULT_TIMEOUT,
) -> JsonType | None:
    """Send an HTTP request to the API. Does not touch the Discord interaction."""
    headers = {"Authorization": f"Bearer {auth_token}"} if auth_token else {}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.request(method, url, json=json, params=params, headers=headers)
    except httpx.RequestError:
        raise ApiError("Could not reach the API.")

    data = _get_json(response)
    _raise_for_status(response, data)

    if expected == "dict" and not isinstance(data, dict):
        raise ApiError("Unexpected API response.")
    if expected == "list" and not isinstance(data, list):
        raise ApiError("Unexpected API response.")

    return data


class ApiClient:
    def __init__(self, url: str, payload: dict[str, object], auth_token: str | None = None) -> None:
        self.url = url
        self.payload = payload
        self.auth_token = auth_token

    async def post_json(self, interaction: Interaction, *, expected: Expected = None, allow_empty: bool = True) -> JsonType:
        await interaction.response.defer(thinking=True)

        data = await request("POST", self.url, json=self.payload, auth_token=self.auth_token, expected=expected)

        if not allow_empty and not data:
            raise ApiError("Empty response.")

        return data

    async def post(self, interaction: Interaction) -> JsonType:
        return await self.post_json(interaction)
