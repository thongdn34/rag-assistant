"""Cleaning of what callers type, before it reaches the database."""

from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, model_validator

from app.core.text import storable


class RequestBody(BaseModel):
    """A JSON body cleaned by `storable`: a NUL, a lone surrogate or very deep nesting would end the request,
    or the run that gets the text later, in a server error."""

    @model_validator(mode="before")
    @classmethod
    def _clean(cls, data: Any) -> Any:
        return storable(data)


QueryText = Annotated[str | None, AfterValidator(storable)]
"""A free-text query parameter."""
