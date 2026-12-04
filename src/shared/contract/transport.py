"""A test's stand-in for the other side of the contract, checked: wraps the
handler a service's tests already give `httpx2.MockTransport` (a fake
hub-service, a fake game server or authoring-service), so every call through
it is checked against the contract both ways — the request the service under
test sent, and the answer the fake gave back.

A violation is raised into the call and also kept in `violations`: a
service that swallows a failed call (a heartbeat, a report retried later)
would otherwise hide it, so a test asserts `violations == []` at its end.
Calls to routes the contract doesn't hold pass unchecked and are kept in
`unchecked`."""
import inspect

import httpx2

from shared.contract.document import ContractDocument, ContractViolation


class ContractTransport(httpx2.MockTransport):
    def __init__(self, handler, document: ContractDocument | None = None) -> None:
        self._document = document or ContractDocument.load()
        self.violations: list[ContractViolation] = []
        self.unchecked: list[str] = []
        super().__init__(self._checked(handler))

    def _checked(self, handler):
        def handle(request: httpx2.Request):
            url = str(request.url)
            if not self._document.covers(request.method, url):
                self.unchecked.append(f"{request.method} {request.url.path}")
                return handler(request)
            self._check(lambda: self._document.check_request(request.method, url, request.headers,
                                                             request.content))
            answer = handler(request)
            if inspect.isawaitable(answer):
                return self._finish(request, answer)
            return self._answered(request, answer)

        return handle

    async def _finish(self, request: httpx2.Request, answer) -> httpx2.Response:
        return self._answered(request, await answer)

    def _answered(self, request: httpx2.Request, response: httpx2.Response) -> httpx2.Response:
        response.read()
        self._check(lambda: self._document.check_response(request.method, str(request.url), response.status_code,
                                                          response.headers, response.content))
        return response

    def _check(self, check) -> None:
        try:
            check()
        except ContractViolation as violation:
            self.violations.append(violation)
            raise
