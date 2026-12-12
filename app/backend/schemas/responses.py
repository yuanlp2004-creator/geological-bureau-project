"""Common validation for public responses that also contain extension fields."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, WithJsonSchema


# Keep the existing integer or decimal representation of stored JSON numbers.
JsonNumber = Annotated[int | float, WithJsonSchema({"type": "number"})]


class OpenResponse(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)
