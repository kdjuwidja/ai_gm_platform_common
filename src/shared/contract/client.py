"""A service's own side of the platform contract, checked: a FastAPI
TestClient whose calls to the /internal/ routes the service serves (`served_by`:
"hub-service", "game-server" or "authoring-service") are checked against the
contract. A request the contract allows must get an answer it allows; a
request it doesn't allow (a test sending a wrong token or a bad body on
purpose) is answered unchecked."""
from fastapi.testclient import TestClient

from shared.contract.document import ContractDocument, ContractViolation


class ContractClient(TestClient):
    def __init__(self, app, served_by: str, document: ContractDocument | None = None, **kwargs) -> None:
        super().__init__(app, **kwargs)
        self._document = document or ContractDocument.load()
        self._served = self._document.operations(served_by)

    def request(self, method, url, *args, **kwargs):
        response = super().request(method, url, *args, **kwargs)
        sent, document = response.request, self._document
        if document.operation(sent.method, str(sent.url)) not in self._served:
            return response
        try:
            document.check_request(sent.method, str(sent.url), sent.headers, sent.content)
        except ContractViolation:
            return response
        document.check_response(sent.method, str(sent.url), response.status_code, response.headers,
                                response.content)
        return response
