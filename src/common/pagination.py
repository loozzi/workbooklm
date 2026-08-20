# /src/common/pagination.py

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PageParams:
    """Parameters for paginating a list of items.

    Attributes:
        page: The page number (1-based).
        page_size: The number of items per page.
    """

    page: int = 1
    page_size: int = 10


@dataclass(frozen=True, slots=True)
class Page[T]:
    """A page of items.

    Attributes:
        items: The items on the page.
        total: The total number of items across all pages.
        page: The current page number (1-based).
        page_size: The number of items per page.
    """

    items: Sequence[T]
    total: int
    page: int
    page_size: int

    @property
    def has_next(self) -> bool:
        """Whether there is a next page."""
        return self.page * self.page_size < self.total

    @property
    def has_previous(self) -> bool:
        """Whether there is a previous page."""
        return self.page > 1
