# /src/common/pagination.py

from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import BaseModel, computed_field


@dataclass(frozen=True, slots=True)
class PageParams:
    """Parameters for paginating a list of items."""

    page: int = 1
    page_size: int = 10

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size


class Page[T](BaseModel):
    """A page of items, plus what a client needs in order to ask for the next one."""

    items: Sequence[T]
    total: int
    page: int
    page_size: int

    @classmethod
    def of(cls, items: Sequence[T], total: int, params: PageParams) -> "Page[T]":
        return cls(items=items, total=total, page=params.page, page_size=params.page_size)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def has_next(self) -> bool:
        """Whether there is a next page."""
        return self.page * self.page_size < self.total

    @computed_field  # type: ignore[prop-decorator]
    @property
    def has_previous(self) -> bool:
        """Whether there is a previous page."""
        return self.page > 1
