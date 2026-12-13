"""Cleaning of what callers type, before it reaches the database."""

from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, model_validator

from app.core.text import without_nul


class RequestBody(BaseModel):
    """A JSON body with NUL characters removed from every string, nested ones too: Postgres stores none, so
    one would end the request (or the run that gets the text later) in a database error."""

    @model_validator(mode="before")
    @classmethod
    def _strip_nul(cls, data: Any) -> Any:
        return without_nul(data)


QueryText = Annotated[str | None, AfterValidator(without_nul)]
"""A free-text query parameter."""
