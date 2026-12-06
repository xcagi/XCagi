"""Account kinds shared by login and permission decisions."""

from typing import Literal, cast, get_args

AccountKind = Literal["personal", "enterprise", "admin"]
VALID_ACCOUNT_KINDS: frozenset[str] = frozenset(get_args(AccountKind))


def normalize_account_kind(raw: object, default: str = "enterprise") -> AccountKind:
    v = str(raw or default).strip().lower()
    if v in VALID_ACCOUNT_KINDS:
        return cast(AccountKind, v)
    normalized_default = str(default).strip().lower()
    if normalized_default in VALID_ACCOUNT_KINDS:
        return cast(AccountKind, normalized_default)
    return "enterprise"
