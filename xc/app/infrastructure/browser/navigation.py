"""One-hop interception shared by explicit top-level Playwright navigations."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote, urljoin, urlsplit

from app.domain.browser_policy import canonical_origin

# Never release a redirect response to Chromium: its next hop may bypass routing.
# This empty document has no script, subresources, referrer, or cached redirect.
EMPTY_NAVIGATION_RESPONSE = {
    "status": 200,
    "headers": {
        "content-type": "text/plain",
        "content-security-policy": "default-src 'none'",
        "referrer-policy": "no-referrer",
        "cache-control": "no-store",
    },
    "body": "",
}


def _request_target(url: str) -> tuple[str, str, bool]:
    # Compare wire path and query without decoding escaped slashes or query values.
    parsed = urlsplit(url)
    safe = "/:@!$&'()*+,;=-._~%"
    return (
        quote(parsed.path or "/", safe=safe),
        quote(parsed.query, safe=safe + "?"),
        "?" in url.partition("#")[0],
    )


def same_navigation_target(left: str, right: str) -> bool:
    return canonical_origin(left) == canonical_origin(right) and _request_target(
        left
    ) == _request_target(right)


class UnconfirmedRedirect(ValueError):
    """The browser did not return the document intercepted for this hop."""


class NavigationHTTPError(RuntimeError):
    """The final main-frame document returned an HTTP error."""


class ExplicitGetNavigation:
    """Follow a bounded same-origin chain for a single explicit page.goto."""

    def __init__(self, url: str) -> None:
        self.url = url
        self._origin = canonical_origin(url)
        self._visited: set[tuple[str, str, bool]] = set()
        self._request: Any = None
        self._destination = ""

    def intercept(self, request: Any, main_frame: Any, status: int, location: str) -> bool:
        if (
            status not in {301, 302, 303, 307, 308}
            or request.method != "GET"
            or not request.is_navigation_request()
            or request.frame is not main_frame
            or self._request is not None
            or len(self._visited) >= 8
            or "\\" in location
            or any(ord(char) <= 32 or ord(char) == 127 for char in location)
        ):
            return False
        try:
            destination = urljoin(request.url, location)
            # urljoin conflates an explicit empty query with an omitted query.
            # Preserve the delimiter, including for fragment-only references.
            _, marker, query = location.partition("#")[0].partition("?")
            if (marker and not query) or (
                location.startswith("#")
                and _request_target(request.url)[2]
                and not urlsplit(request.url).query
            ):
                head, separator, fragment = destination.partition("#")
                destination = head.partition("?")[0] + "?" + separator + fragment
            if (
                canonical_origin(request.url) != self._origin
                or _request_target(request.url) != _request_target(self.url)
                or canonical_origin(destination) != self._origin
            ):
                return False
            self._visited.add(_request_target(request.url))
            if _request_target(destination) in self._visited:
                return False
            fragment = urlsplit(self.url).fragment
            if fragment and "#" not in location:
                destination += "#" + fragment
        except (ValueError, UnicodeError):
            return False
        self._request = request
        self._destination = destination
        return True

    def advance(self, response: Any) -> bool:
        if self._request is None:
            if self._visited and response is None:
                raise UnconfirmedRedirect("browser_redirect_document_unavailable")
            if response is not None and response.status >= 400:
                raise NavigationHTTPError(response.status)
            return False
        if response is None or response.request is not self._request:
            raise UnconfirmedRedirect("browser_redirect_request_mismatch")
        self._request = None
        self.url = self._destination
        return True
