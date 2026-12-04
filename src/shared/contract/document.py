"""The platform contract (platform ADR 008) as a test checks it: the OpenAPI
document beside this file, and one call between the platform and a product
checked against it — the request a caller sent, the answer a server gave.

A call is given as plain parts (method, URL, headers, body), so it works
with whichever HTTP client made it: httpx2 in the services' fakes, httpx in
FastAPI's TestClient. A call to a route the contract doesn't hold (a
product's own /internal/ routes) is no business of the contract's:
`covers` says which those are.

Answers with a status the contract doesn't name are violations, except a
5xx: a server failing is outside any contract."""
import re
from functools import cache
from pathlib import Path
from typing import Mapping
from urllib.parse import parse_qs, urlsplit

import yaml
from openapi_core import OpenAPI
from openapi_core.datatypes import RequestParameters
from openapi_core.validation.request.exceptions import RequestValidationError
from openapi_core.validation.response.exceptions import ResponseValidationError
from werkzeug.datastructures import Headers, ImmutableMultiDict

DOCUMENT = Path(__file__).with_name("platform-internal.openapi.yaml")
METHODS = ("get", "post", "put", "patch", "delete")


class ContractViolation(AssertionError):
    """A call the contract doesn't allow: which call, and what's wrong with it."""


class _Request:
    """One request, as openapi-core reads it."""

    def __init__(self, method: str, url: str, headers: Mapping[str, str], body: bytes | None) -> None:
        parts = urlsplit(url)
        self.method = method.lower()
        self.host_url = f"{parts.scheme or 'http'}://{parts.netloc or 'service'}"
        self.path = parts.path
        self.body = body or None
        header = Headers(dict(headers))
        self.content_type = header.get("Content-Type", "application/json") if self.body else ""
        self.parameters = RequestParameters(query=ImmutableMultiDict(parse_qs(parts.query)), header=header)


class _Response:
    """One answer, as openapi-core reads it."""

    def __init__(self, status_code: int, headers: Mapping[str, str], body: bytes | None) -> None:
        self.status_code = status_code
        self.headers = Headers(dict(headers))
        self.data = body or b""
        self.content_type = self.headers.get("Content-Type", "") if self.data else ""


class ContractDocument:
    """The contract, loaded once (`ContractDocument.load()`)."""

    def __init__(self, path: Path = DOCUMENT) -> None:
        self._spec = yaml.safe_load(path.read_text(encoding="utf-8"))
        self._openapi = OpenAPI.from_dict(self._spec)
        self._routes = [(method, template, _pattern(template), operation)
                        for template, item in self._spec["paths"].items()
                        for method, operation in item.items() if method in METHODS]

    @classmethod
    @cache
    def load(cls) -> "ContractDocument":
        return cls()

    @property
    def version(self) -> str:
        return self._spec["info"]["version"]

    def operations(self, served_by: str | None = None) -> set[tuple[str, str]]:
        """(METHOD, path template) of every route — only those `served_by`
        serves ("hub-service", "game-server", "authoring-service") if given."""
        return {(method.upper(), template) for method, template, _, operation in self._routes
                if served_by is None or served_by in operation.get("tags", [])}

    def operation(self, method: str, url: str) -> tuple[str, str] | None:
        """(METHOD, path template) of the route this call is on; None if the contract doesn't hold it."""
        route = self._route(method, url)
        return (route[0].upper(), route[1]) if route else None

    def covers(self, method: str, url: str) -> bool:
        return self._route(method, url) is not None

    def check_request(self, method: str, url: str, headers: Mapping[str, str], body: bytes | None) -> None:
        """Raises ContractViolation unless the contract allows this request."""
        self._require_route(method, url)
        try:
            self._openapi.validate_request(_Request(method, url, headers, body))
        except RequestValidationError as e:
            raise ContractViolation(_describe(method, url, "request", e)) from e

    def check_response(self, method: str, url: str, status_code: int, headers: Mapping[str, str],
                       body: bytes | None) -> None:
        """Raises ContractViolation unless the contract allows this answer to
        a request on this route (any 5xx is let through)."""
        route = self._require_route(method, url)
        if status_code >= 500 and str(status_code) not in route[3].get("responses", {}):
            return
        try:
            self._openapi.validate_response(_Request(method, url, {}, None), _Response(status_code, headers, body))
        except ResponseValidationError as e:
            raise ContractViolation(_describe(method, url, f"{status_code} answer", e)) from e
        except Exception as e:  # an answer the route doesn't list
            raise ContractViolation(f"{method.upper()} {urlsplit(url).path}: {status_code} is not an answer "
                                    f"the contract names ({e})") from e

    def check_exchange(self, request, response) -> None:
        """Both halves of one call, from httpx- or httpx2-shaped objects
        (`.method`, `.url`, `.headers`, `.content`, `.status_code`)."""
        url = str(request.url)
        self.check_request(request.method, url, request.headers, request.content)
        self.check_response(request.method, url, response.status_code, response.headers, response.content)

    def _route(self, method: str, url: str):
        path = urlsplit(url).path
        return next((route for route in self._routes if route[0] == method.lower() and route[2].fullmatch(path)), None)

    def _require_route(self, method: str, url: str):
        route = self._route(method, url)
        if route is None:
            raise ContractViolation(f"{method.upper()} {urlsplit(url).path} is not a route of the contract")
        return route


def _pattern(template: str) -> re.Pattern:
    return re.compile(re.sub(r"\\\{[^/]+?\\\}", "[^/]+", re.escape(template)))


def _describe(method: str, url: str, what: str, error: Exception) -> str:
    """Which call, and each thing wrong with it: a body's every failing field, by its path."""
    cause = error.__cause__ or error
    schema_errors = getattr(cause, "schema_errors", None) or []
    details = "; ".join(f"{'/'.join(str(p) for p in s.path) or '(body)'}: {s.message}" for s in schema_errors)
    return f"{method.upper()} {urlsplit(url).path}: {what} breaks the contract: {details or cause}"
