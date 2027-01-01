"""Core outbound HTTP: same-origin redirects only.

All credentialed/configured urllib clients call outbound.urlopen (or
build_opener) so a redirect to another origin is refused before any request
or header is sent there. This does not mutate urllib's process-wide default
opener.
"""

from __future__ import annotations

from spooler_plugin.http import (
    RedirectRefused,
    ResponseTooLarge,
    SameOriginRedirectHandler,
    build_opener,
    read_bounded,
    urlopen,
)

__all__ = ["RedirectRefused", "ResponseTooLarge", "SameOriginRedirectHandler",
           "build_opener", "read_bounded", "urlopen"]
