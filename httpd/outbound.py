"""Core outbound HTTP: same-origin redirects only.

All credentialed/configured urllib clients call outbound.urlopen (or
build_opener) so a redirect to another origin is refused before any request
or header is sent there. This does not mutate urllib's process-wide default
opener.
"""

from __future__ import annotations

from spooler_plugin.http import (
    RedirectRefused,
    SameOriginRedirectHandler,
    build_opener,
    urlopen,
)

__all__ = ["RedirectRefused", "SameOriginRedirectHandler", "build_opener", "urlopen"]
