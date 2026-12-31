import asyncio
import os
import time
from typing import Final

from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtNetwork import QNetworkCookie
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile

from eksi.errors import ClearanceError

CLEARANCE_TIMEOUT: Final = 30.0

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # Qt needs no X11 or Wayland display
os.environ["QT_LOGGING_RULES"] = "*=false"  # keep the page's console messages off the pager
os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = "--log-level=3"  # keep Chromium's own errors off the pager


async def get_clearance_from_browser() -> tuple[str, str]:
    app = QGuiApplication.instance() or QGuiApplication([])
    profile = QWebEngineProfile()
    page = QWebEnginePage(profile)
    cookies: dict[str, str] = {}

    def on_cookie(cookie: QNetworkCookie) -> None:
        cookies[cookie.name().toStdString()] = cookie.value().toStdString()

    profile.cookieStore().cookieAdded.connect(on_cookie)
    page.load(QUrl("https://eksisozluk.com/"))

    deadline = time.monotonic() + CLEARANCE_TIMEOUT
    try:
        while "cf_clearance" not in cookies:
            if time.monotonic() > deadline:
                raise ClearanceError("Cloudflare doğrulaması zaman aşımına uğradı.")
            app.processEvents()
            await asyncio.sleep(0.01)  # lets the event loop run, so Ctrl+C can stop the wait
    finally:
        del page  # Qt warns when a profile is freed before its page

    return profile.httpUserAgent(), cookies["cf_clearance"]
