"""Common validation for public responses that also contain extension fields."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, WithJsonSchema


# Keep the existing integer or decimal representation of stored JSON numbers.
JsonNumber = Annotated[int | float, WithJsonSchema({"type": "number"})]


class ContractResponse(BaseModel):
    # The generator discovers response roots via OpenAPI, including arrays and unions.
    model_config = ConfigDict(json_schema_extra={"x-geospectrum-contract": True})


class OpenResponse(ContractResponse):
    model_config = ConfigDict(extra="allow", strict=True)
