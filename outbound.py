"""Core outbound HTTP: same-origin redirects only.

Installs the shared opener so existing urllib.request.urlopen callers keep
refusing cross-origin redirects, and exposes urlopen/build_opener for code
that wants the policy explicitly.
"""

from __future__ import annotations

import urllib.request

from spooler_plugin.http import (
    RedirectRefused,
    SameOriginRedirectHandler,
    build_opener,
    install_default_opener,
)

install_default_opener()


def urlopen(req, timeout: float | None = None):
    """Open a request through the installed same-origin redirect opener.

    Calls urllib.request.urlopen at call time so tests can patch it.
    """
    return urllib.request.urlopen(req, timeout=timeout)


__all__ = ["RedirectRefused", "SameOriginRedirectHandler", "build_opener", "urlopen"]
