# /src/rag/tokens.py

from functools import lru_cache

import tiktoken


@lru_cache(maxsize=8)
def encoding(name: str = "cl100k_base") -> tiktoken.Encoding:
    """Built once per name: `get_encoding` reads the BPE ranks from disk."""
    return tiktoken.get_encoding(name)
