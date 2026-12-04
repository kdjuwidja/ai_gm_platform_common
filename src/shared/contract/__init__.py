"""The platform contract (platform ADR 008): its OpenAPI document and the
checker every service's tests run their fakes through. Needs the `contract`
extra (ai-gm-shared[contract])."""
from shared.contract.client import ContractClient
from shared.contract.document import ContractDocument, ContractViolation
from shared.contract.transport import ContractTransport

__all__ = ["ContractClient", "ContractDocument", "ContractTransport", "ContractViolation"]
