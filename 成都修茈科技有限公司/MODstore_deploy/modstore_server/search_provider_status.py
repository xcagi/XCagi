"""Safe status classification from provider transport, never exception messages."""

from __future__ import annotations

import httpx

from xcagi_common.web_evidence import PROVIDER_REASONS

PROVIDER_CODES = frozenset(PROVIDER_REASONS)


def public_code(value: object) -> str:
    return value if isinstance(value, str) and value in PROVIDER_CODES else "provider_unknown_response"


class ProviderFailure(RuntimeError):
    def __init__(self, code: str, *, stop: bool = False, observed=()):
        self.code = public_code(code)
        self.observed = tuple(dict.fromkeys(public_code(value) for value in observed)) or (self.code,)
        self.stop = stop
        super().__init__(self.code)


def failure_code(error: BaseException) -> str:
    if isinstance(error, ProviderFailure):
        return error.code
    if isinstance(error, (TimeoutError, httpx.TimeoutException)):
        return "provider_timeout"
    if isinstance(error, httpx.HTTPStatusError):
        return http_failure(error.response.status_code).code
    if isinstance(error, (OSError, httpx.RequestError, ImportError)):
        return "provider_unavailable"
    return "provider_unknown_response"


def failure_codes(error: BaseException) -> tuple[str, ...]:
    return error.observed if isinstance(error, ProviderFailure) else (failure_code(error),)


def combined_status(values) -> str:
    codes = {public_code(value) for value in values}
    return next(iter(codes)) if len(codes) == 1 else "provider_mixed_outcomes" if codes else "no_candidates"


def http_failure(status: int) -> ProviderFailure:
    if status == 429:
        return ProviderFailure("provider_rate_limited", stop=True)
    if status in (408, 504):
        return ProviderFailure("provider_timeout")
    if 400 <= status < 500:
        return ProviderFailure("provider_rejected", stop=True)
    if status >= 500:
        return ProviderFailure("provider_unavailable")
    return ProviderFailure("provider_unknown_response", stop=True)


def check_http(response: httpx.Response) -> None:
    if response.status_code != 200:
        # A successful HTTP transport (e.g. 202) isn't a completed search.
        raise http_failure(response.status_code)


def json_candidates(response: httpx.Response) -> list:
    check_http(response)
    try:
        data = response.json()
    except (ValueError, RecursionError):
        raise ProviderFailure("provider_invalid_response") from None
    if isinstance(data, dict) and data.get("error"):
        # Do not guess quota or authentication from free-form provider error text.
        raise ProviderFailure("provider_unknown_response")
    rows = data.get("results") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ProviderFailure("provider_invalid_response")
    if not rows and data.get("unresponsive_engines"):
        raise ProviderFailure("provider_unknown_response")
    return rows


class ProviderRows(list):
    """List-compatible candidates with safe evidence from earlier reading paths."""

    def __init__(self, rows, observed=()):
        super().__init__(rows)
        self.observed = tuple(dict.fromkeys(value for value in observed if isinstance(value, str) and value in PROVIDER_CODES))


def record_path_failure(error: BaseException, observed: list[str]) -> None:
    codes = failure_codes(error)
    if ((isinstance(error, ProviderFailure) and error.stop)
            or failure_code(error) in ("provider_rejected", "provider_rate_limited")):
        raise ProviderFailure(failure_code(error), stop=True, observed=[*observed, *codes]) from None
    observed.extend(codes)


def finish_paths(observed: list[str]) -> ProviderRows:
    code = combined_status(observed)
    if code == "no_candidates":
        return ProviderRows([], observed)
    raise ProviderFailure(code, observed=observed)
