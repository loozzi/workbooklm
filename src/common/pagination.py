# /src/common/pagination.py

from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import BaseModel, computed_field


@dataclass(frozen=True, slots=True)
class PageParams:
    """Parameters for paginating a list of items.

    Attributes:
        page: The page number (1-based).
        page_size: The number of items per page.
    """

    page: int = 1
    page_size: int = 10


class Page[T](BaseModel):
    """A page of items, plus what a client needs in order to ask for the next one.

    A BaseModel rather than a dataclass because has_next/has_previous have to reach
    the caller: as plain properties they were computed on the server and then dropped
    on the way out, leaving every client to reimplement the arithmetic this class
    exists to own. @computed_field is what puts a derived value into both the
    serialized body and the OpenAPI schema.

    Attributes:
        items: The items on the page.
        total: The total number of items across all pages.
        page: The current page number (1-based).
        page_size: The number of items per page — as *requested*, not len(items). A
            short final page still has to report the size it was asked for, or
            has_next computes from the wrong denominator and never terminates.
    """

    items: Sequence[T]
    total: int
    page: int
    page_size: int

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
