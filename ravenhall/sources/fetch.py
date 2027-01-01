"""Reads public pages politely: obeys robots.txt, goes slowly, and stops when a site says no."""
import time
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

AGENT = "RavenhallBot/0.1"
DELAY = 4.0


class Blocked(Exception):
    """The site refused us. We stop instead of looking for a way around."""


class Gone(Exception):
    """The page no longer exists."""


class SlowDown(Exception):
    """The site asked us to wait."""


class Fetcher:
    def __init__(self, transport=None, delay=DELAY):
        self.http = httpx.Client(headers={"User-Agent": AGENT}, timeout=30, transport=transport)
        self.delay, self.last, self.robots = delay, {}, {}

    def _get(self, url):
        host = urlsplit(url).netloc
        wait = self.last.get(host, 0) + self.delay - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            return self.http.get(url)
        finally:
            self.last[host] = time.monotonic()

    def allowed(self, url):
        p = urlsplit(url)
        when, rp = self.robots.get(p.netloc, (0, None))
        if rp is None or time.monotonic() - when > 3600:
            r = self._get(f"{p.scheme}://{p.netloc}/robots.txt")
            rp = RobotFileParser()
            if r.status_code in (401, 403):
                rp.disallow_all = True
            elif 400 <= r.status_code < 500 and r.status_code != 429:
                rp.allow_all = True
            elif r.status_code != 200:
                raise SlowDown(f"robots.txt answered {r.status_code}")
            else:
                rp.parse(r.text.splitlines())
            rp.modified()
            self.robots[p.netloc] = (time.monotonic(), rp)
        return rp.can_fetch(AGENT, url)

    def page(self, url):
        host = urlsplit(url).netloc
        for _ in range(4):
            if not self.allowed(url):
                raise Blocked("The site's robots.txt does not allow this page")
            r = self._get(url)
            if r.is_redirect:
                url = urljoin(url, r.headers["location"])
                if urlsplit(url).netloc != host:
                    raise Blocked("The page redirects to another site")
                continue
            if r.status_code in (401, 403, 451):
                raise Blocked(f"The site refused the request ({r.status_code})")
            if r.status_code in (404, 410):
                raise Gone(url)
            if r.status_code in (429, 503):
                raise SlowDown(f"The site asked us to slow down ({r.status_code})")
            r.raise_for_status()
            return r.text
        raise Blocked("The page redirects in a loop")
