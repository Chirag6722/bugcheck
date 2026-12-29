"""The only part of bugcheck that talks to GitHub, and the start of the second workflow, the one that writes the comment.

comment/action.yml starts this file with "python3 -I". The token that it gets may write into the project. So:
- it goes only to HOST. GitHub sends the download of the archive to another computer, and that one gets no token;
- nothing is followed by itself, every answer has a limit for its size and its time, and nothing is asked a second time;
- only fixed words are printed. An error message can hold the token or a stranger's text, and GitHub obeys some printed lines.
"""

import http.client
import json
import os
import re
import signal
import ssl
import sys
from pathlib import Path
from urllib.parse import urlsplit

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bugcheck import comment

HOST = "api.github.com"
ARCHIVE = re.compile(r"/repos/[\w.-]+/[\w.-]+/actions/artifacts/\d+/zip", re.ASCII)
MOST_ARCHIVE = comment.MOST_BYTES
MOST_LIST = 50_000_000  # 100 comments with 65,536 letters each must fit. Else a stranger could keep our comment away
SILENCE, SECONDS = 10, 30  # without any data, and for one question with everything that belongs to it
NO_TOKEN = "stopped: there is no token. The action of bugcheck gives it to this program"
STOPPED = "stopped: somebody ended this job"
BROKEN = "stopped: a mistake in bugcheck itself"


def ask(host, method, path, headers, body, most):
    """One question and its answer: the status, the address to look at instead (or None), and the content."""
    connection = None
    try:
        connection = http.client.HTTPSConnection(host, 443, timeout=SILENCE, context=ssl.create_default_context())
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        if response.status == 302:  # only the address counts
            return response.status, response.getheader("Location"), b""
        parts, size = [], 0
        while part := response.read1(65_536):
            parts.append(part)
            size += len(part)
            if size > most:
                raise OSError("too big")
        # Python does not say it if the connection ends too early. And without a length, nobody can know it
        if response.length or response.length is None and not response.chunked:
            raise OSError("not complete")
        return response.status, None, b"".join(parts)
    except http.client.HTTPException:
        raise OSError("not a right answer") from None
    finally:
        if connection:
            connection.close()


def too_late(*_):
    raise TimeoutError


def download(address):
    """From the computer that GitHub names. Without the token, and it cannot send us further."""
    place = urlsplit(address or "")
    if place.scheme != "https" or not place.hostname or place.port not in (None, 443) or "@" in place.netloc:
        raise OSError("not a right address")
    status, _, content = ask(place.hostname, "GET", place._replace(scheme="", netloc="", fragment="").geturl() or "/", {}, None, MOST_ARCHIVE)
    return status, content


def talk_with(token):
    """The function that comment.handle() needs."""
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
               "User-Agent": "bugcheck"}

    def talk(method, path, body=None):
        more = {} if body is None else {"Content-Type": "application/json"}
        data = None if body is None else json.dumps(body).encode()
        signal.signal(signal.SIGALRM, too_late)  # SILENCE alone is not enough: one letter every few seconds is no silence
        signal.setitimer(signal.ITIMER_REAL, SECONDS)
        try:
            status, address, content = ask(HOST, method, path, {**headers, **more}, data, MOST_LIST)
            if method == "GET" and status == 302 and ARCHIVE.fullmatch(path):
                return download(address)
            return status, content
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
    return talk


def run():
    token = os.environ.pop("BUGCHECK_TOKEN", "").strip()
    if not token:
        return NO_TOKEN
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    except (KeyError, OSError, ValueError, RecursionError):
        return comment.BAD_EVENT
    return comment.handle(event, talk_with(token))


def main():
    try:
        said = run()
    except KeyboardInterrupt:  # this is how GitHub stops a job
        said = STOPPED
    except Exception:  # its message could hold anything
        said = BROKEN
    print(f"bugcheck: {said}", flush=True)
    return int(said in (NO_TOKEN, STOPPED, BROKEN, comment.BAD_EVENT, comment.BAD_ANSWER))


if __name__ == "__main__":
    sys.exit(main())
