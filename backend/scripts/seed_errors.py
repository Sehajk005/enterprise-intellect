"""The seed scripts' shared error type.

Lives in its own module so ``seed.py`` (which may run as ``__main__``) and ``seed_documents.py``
raise and catch the very same class.
"""


class SeedError(Exception):
    """Bad seed input; the message names the variable or file, never the value of a secret."""
