"""The real talk with GitHub, against a false server on this computer. It speaks real https, with a certificate made here.

Only one thing is changed: where a name leads to. The program itself has no special way for tests.
"""

import json
import os
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from bugcheck import comment, talk
from test_comment import BOT, COMMIT, OLD, FalseGitHub, data, happened, packed

TOKEN = "made-up-token-0123456789"
STORAGE = "storage.example.com"
SAVED = "/file?signature=made-up"
ZIP = "/repos/owner/chip/actions/artifacts/50/zip"
pytestmark = pytest.mark.skipif(not shutil.which("openssl"), reason="needs the program openssl to make a certificate")


def certificate(folder, name):
    """A certificate for this name that nobody has signed. It is right only for a program that is told to trust it."""
    cert, key, about = (folder / f"{name}.{end}" for end in ("pem", "key", "txt"))
    about.write_text(f"[req]\ndistinguished_name = name\nx509_extensions = more\nprompt = no\n[name]\nCN = {name}\n[more]\n"
                     f"subjectAltName = DNS:{name}\nbasicConstraints = critical,CA:TRUE\nkeyUsage = critical,digitalSignature,keyCertSign\n"
                     "subjectKeyIdentifier = hash\n")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "2", "-config", about,
                    "-keyout", key, "-out", cert], check=True, capture_output=True)
    return cert, key


@pytest.fixture(scope="session")
def certificates(tmp_path_factory):
    folder = tmp_path_factory.mktemp("certificates")
    return {name: certificate(folder, name) for name in (talk.HOST, STORAGE, "other.example.com")}


class Server:
    """Answers with what the test says, and remembers each question."""
    def __init__(self, cert, answer):
        self.seen, server = [], self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                server.seen.append((self.command, self.path, dict(self.headers), body))
                answer(self, self.command, self.path, json.loads(body) if body else None)
                self.close_connection = True

            do_POST = do_PATCH = do_GET

            def log_message(self, *_):
                pass

        class Quiet(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, *_):
                pass  # the program hangs up on purpose

        self.server = Quiet(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(*cert)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True, do_handshake_on_connect=False)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()  # so it also stops fast


def send(handler, status, content=b"", **headers):
    handler.send_response(status)
    for name, value in {"Content-Length": str(len(content)), **headers}.items():
        handler.send_header(name, value)
    handler.end_headers()
    handler.wfile.write(content)


@pytest.fixture
def net(certificates, tmp_path, monkeypatch):
    """Both false computers. Every name leads to one of them, or nowhere. api and storage say how they answer."""
    class Net:
        github = FalseGitHub(data())
        location = f"https://{STORAGE}{SAVED}"
        asked, leads = [], {}  # which names the program wanted to reach, and where each one leads to

        def api(self, handler, method, path, body):
            status, content = self.github(method, path, body)
            if path.endswith("/zip"):
                self.archive = content
                return send(handler, 302, Location=self.location)
            send(handler, status, content)

        def storage(self, handler, method, path, body):
            send(handler, 200, self.archive)

    net = Net()
    servers = {name: Server(certificates[name], lambda *given, role=role: getattr(net, role)(*given))
               for name, role in ((talk.HOST, "api"), (STORAGE, "storage"))}
    net.api_seen, net.storage_seen = servers[talk.HOST].seen, servers[STORAGE].seen
    net.asked, net.leads = [], {name: server.port for name, server in servers.items()}
    real = socket.create_connection

    def lead(address, *args, **more):
        net.asked.append(address)
        if address[0] not in net.leads or address[1] != 443:
            raise ConnectionRefusedError("this name leads nowhere")
        return real(("127.0.0.1", net.leads[address[0]]), *args, **more)

    monkeypatch.setattr(socket, "create_connection", lead)

    def trust(*names):
        file = tmp_path / "trusted.pem"
        file.write_text("".join(certificates[name][0].read_text() for name in names))
        monkeypatch.setenv("SSL_CERT_FILE", str(file))
        monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path / "nothing"))
    net.trust = trust
    trust(talk.HOST, STORAGE)
    yield net
    for server in servers.values():
        server.server.shutdown()
        server.server.server_close()


@pytest.fixture
def start(net, tmp_path, monkeypatch, capfd):
    """Starts B like its action does. It may print only one of our fixed sentences."""
    def run(event=None, token=TOKEN):
        file = tmp_path / "event.json"
        file.write_text(json.dumps(event or happened()))
        monkeypatch.setenv("GITHUB_EVENT_PATH", str(file))
        monkeypatch.setenv("BUGCHECK_TOKEN", token)
        code = talk.main()
        assert signal.getitimer(signal.ITIMER_REAL)[0] == 0, "the clock still runs"
        out, err = capfd.readouterr()
        said = out.removeprefix("bugcheck: ").removesuffix("\n")
        assert out == f"bugcheck: {said}\n" and err == "" and said in (*comment.OUTCOMES, talk.NO_TOKEN, talk.STOPPED, talk.BROKEN)
        return code, said
    return run


def test_the_whole_way(net, start):
    assert start() == (0, comment.NEW)
    new, = net.github.comments
    assert new["user"] == BOT and "`busy`" in new["body"] and "(run for commit `abc1234`)" in new["body"]
    assert net.asked == [(talk.HOST, 443)] * 3 + [(STORAGE, 443)] + [(talk.HOST, 443)] * 3
    method, path, headers, body = net.api_seen[-1]
    assert (method, path) == ("POST", "/repos/owner/chip/issues/7/comments") and json.loads(body) == {"body": new["body"]}
    assert headers["Content-Type"] == "application/json" and headers["User-Agent"] and headers["X-GitHub-Api-Version"] == "2022-11-28"
    assert start() == (0, comment.CHANGED) and len(net.github.comments) == 1 and net.api_seen[-1][0] == "PATCH"


# The token

def test_the_token_goes_only_to_github(net, start):
    assert start() == (0, comment.NEW)
    assert all(headers["Authorization"] == f"Bearer {TOKEN}" for _, _, headers, _ in net.api_seen)
    assert len(net.storage_seen) == 1 and TOKEN not in str(net.storage_seen) and "Authorization" not in net.storage_seen[0][2]
    assert net.storage_seen[0][:2] == ("GET", SAVED)


@pytest.mark.parametrize("token", ["", " ", "\n"])
def test_no_token(net, start, token):
    assert start(token=token) == (1, talk.NO_TOKEN) and net.asked == []


def test_a_token_that_cannot_be_sent_is_not_printed(net, start):
    assert start(token="made\nup") == (1, comment.BAD_ANSWER) and net.api_seen == []


def test_the_token_is_gone_from_the_environment(net, start):
    """Nothing is started after that. But if somebody adds a program later, it does not get the token."""
    assert start() == (0, comment.NEW) and "BUGCHECK_TOKEN" not in os.environ


# Where it goes

@pytest.mark.parametrize("begin, rest", [
    ("http:", f"//{STORAGE}{SAVED}"), ("https:", f"//{STORAGE}:8443{SAVED}"), ("https:", f"//user:word@{STORAGE}{SAVED}"),
    ("", f"//{STORAGE}{SAVED}"), ("", SAVED), ("", ""), ("https:", f"//a b{SAVED}"), ("https:", f"//[{SAVED}"), ("https:", f"//{STORAGE}:x{SAVED}"),
    ("file:", "///etc/passwd"), ("https:", "//"), ("https:", "///file"), ("https:", "//["), ("https:", f"//{STORAGE}/a b")])
def test_a_wrong_address_for_the_archive(net, start, begin, rest):
    net.location = begin + rest
    assert start() == (1, comment.BAD_ANSWER) and net.github.nothing_written and net.storage_seen == []
    assert all(address == (talk.HOST, 443) for address in net.asked)


def test_no_address_for_the_archive(net, start, monkeypatch):
    plain = net.api

    def api(handler, method, path, body):
        send(handler, 302) if path.endswith("/zip") else plain(handler, method, path, body)
    monkeypatch.setattr(net, "api", api)
    assert start() == (1, comment.BAD_ANSWER) and net.github.nothing_written


def test_the_second_computer_cannot_send_it_further(net, start, monkeypatch):
    monkeypatch.setattr(net, "storage", lambda handler, *_: send(handler, 302, Location=f"https://{STORAGE}/again"))
    assert start() == (1, comment.BAD_ANSWER) and len(net.storage_seen) == 1 and net.github.nothing_written


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("number", [1, 2, 4, 5, 6])
def test_other_questions_are_not_sent_further(net, start, monkeypatch, number, status):
    plain = net.api

    def api(handler, method, path, body):
        if len(net.api_seen) == number:
            return send(handler, status, Location=f"https://{STORAGE}/evil")
        plain(handler, method, path, body)
    monkeypatch.setattr(net, "api", api)
    assert start() == (1, comment.BAD_ANSWER)
    assert net.github.nothing_written and len(net.storage_seen) == (number > 3) and "/evil" not in str(net.storage_seen)


def test_the_settings_of_a_proxy_are_not_used(net, start, monkeypatch):
    for name in "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY":
        monkeypatch.setenv(name, "http://other.example.com:8080")
    assert start() == (0, comment.NEW) and {name for name, _ in net.asked} == {talk.HOST, STORAGE}


# The certificate

def test_a_certificate_that_nobody_trusts(net, start):
    net.trust(STORAGE)
    assert start() == (1, comment.BAD_ANSWER) and net.api_seen == []  # so nobody has seen the token
    net.trust(talk.HOST)
    assert start() == (1, comment.BAD_ANSWER) and net.storage_seen == [] and net.github.nothing_written


def test_a_certificate_for_another_name(certificates, net, start):
    """The certificate is trusted, but it is for another name."""
    other = Server(certificates["other.example.com"], lambda handler, *_: send(handler, 200, b"[]"))
    net.trust(talk.HOST, STORAGE, "other.example.com")
    net.leads[talk.HOST] = other.port
    assert start() == (1, comment.BAD_ANSWER) and net.asked == [(talk.HOST, 443)] and other.seen == []


# Size and time

def endless(handler, _=None, *more):
    """Sends more and more, until the other side hangs up. It says nothing about the size. After 30 MB it stops, or the test would not end."""
    handler.send_response(200)
    handler.end_headers()
    try:
        for _ in range(300):
            handler.wfile.write(b"[" * 100_000)
    except OSError:
        handler.server.stopped = True


@pytest.mark.parametrize("part, most", [("storage", "MOST_ARCHIVE"), ("api", "MOST_LIST")])
def test_an_answer_without_an_end(net, start, monkeypatch, part, most):
    monkeypatch.setattr(talk, most, 300_000)
    servers = []
    monkeypatch.setattr(net, part, lambda handler, *_: servers.append(handler.server) or endless(handler))
    began = time.monotonic()
    assert start() == (1, comment.BAD_ANSWER) and net.github.nothing_written and time.monotonic() - began < 5
    server, = servers
    while not getattr(server, "stopped", False) and time.monotonic() - began < 10:
        time.sleep(0.05)
    assert server.stopped


def test_an_archive_of_the_biggest_size(net, start):
    net.github = FalseGitHub(packed(json.dumps(data()).encode().ljust(comment.MOST_BYTES - 1000), how=0))
    assert comment.MOST_BYTES - 1000 < len(net.github.archives[0]) <= comment.MOST_BYTES and start() == (0, comment.NEW)


@pytest.mark.parametrize("cut", [
    b"HTTP/1.1 200 OK\r\nContent-Length: 5000\r\n\r\nPK", b"HTTP/1.1 200 OK\r\n\r\nPK", b"HTTP/1.1 200 OK\r\nContent-Type: a",
    b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\nPK\r\n"])
def test_our_old_comment_stays_if_the_archive_is_cut(net, start, monkeypatch, cut):
    net.github = FalseGitHub(data(), [(BOT, OLD)])
    monkeypatch.setattr(net, "storage", lambda handler, *_: handler.wfile.write(cut))
    assert start() == (1, comment.BAD_ANSWER) and net.github.nothing_written


def test_100_very_long_comments_fit(net, start):
    long = "\u20ac" * 65_536  # GitHub counts letters, and this one has three bytes, or six in the answer
    net.github.comments = [{"id": number, "user": {"login": "stranger", "type": "User"}, "body": long} for number in range(100)] \
        + [{"id": 900, "user": BOT, "body": OLD}]
    assert start() == (0, comment.CHANGED) and "`busy`" in net.github.comments[-1]["body"]


OK, PARTS = b"HTTP/1.1 200 OK\r\n", b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
SLOW = {  # what comes at once, and what comes again and again after it. Each piece comes in time, but the end never comes
    "the first line": (b"HTTP/1.1 200 ", b"x"),
    "one line above the content": (OK + b"X: ", b"x"),
    "many lines above the content": (OK, b"X: x\r\n"),
    "not yet, not yet": (b"", b"HTTP/1.1 100 Continue\r\n\r\n"),
    "the content": (OK + b"Content-Length: 1000\r\n\r\n", b" "),
    "the content in parts": (PARTS, b"1\r\n \r\n"),
    "the size of a part": (PARTS, b"0"),
    "lines after the last part": (PARTS + b"0\r\n", b"X: x\r\n"),
}


@pytest.mark.parametrize("part", ["storage", "api"])
@pytest.mark.parametrize("which", SLOW)
def test_an_answer_that_comes_too_slowly(net, start, monkeypatch, part, which):
    def answer(handler, *_):
        first, more = SLOW[which]
        handler.wfile.write(first)
        for _ in range(80):
            handler.wfile.write(more)
            time.sleep(0.1)
    monkeypatch.setattr(talk, "SECONDS", 1)
    monkeypatch.setattr(net, part, answer)
    began = time.monotonic()
    assert start() == (1, comment.BAD_ANSWER) and net.github.nothing_written and time.monotonic() - began < 4


@pytest.mark.parametrize("part", ["storage", "api"])
def test_no_answer_at_all(net, start, monkeypatch, part):
    monkeypatch.setattr(talk, "SILENCE", 1)
    monkeypatch.setattr(net, part, lambda *_: time.sleep(6))
    began = time.monotonic()
    assert start() == (1, comment.BAD_ANSWER) and net.github.nothing_written and time.monotonic() - began < 4


def test_the_clock_starts_again_for_each_question(net, start, monkeypatch):
    """Six questions with 0.3 seconds each are fine, also if one alone may only take one second."""
    monkeypatch.setattr(talk, "SECONDS", 1)
    plain = net.api
    monkeypatch.setattr(net, "api", lambda *given: time.sleep(0.3) or plain(*given))
    assert start() == (0, comment.NEW)


# Other answers

@pytest.mark.parametrize("raw", [
    b"", b"EVIL\r\n\r\n", b"HTTP/1.1 999999 X\r\n\r\n",
    b"HTTP/1.1 200 OK\r\nContent-Length: 50\r\n\r\n[]",  # cut. As it is, it would mean "no pull request"
    b"HTTP/1.1 200 OK\r\n\r\n[]", b"HTTP/1.1 200 OK\r\nConte",  # nobody can know if this is complete
    b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nEVIL\r\n", b"HTTP/1.1 200 OK\r\nX: " + b"a" * 70_000 + b"\r\n\r\n"])
@pytest.mark.parametrize("part", ["storage", "api"])
def test_an_answer_that_is_not_right(net, start, monkeypatch, part, raw):
    monkeypatch.setattr(net, part, lambda handler, *_: handler.wfile.write(raw))
    assert start() == (1, comment.BAD_ANSWER) and net.github.nothing_written


def test_answers_in_pieces(net, start, monkeypatch):
    """Then no answer says how long it is, but each one says where it ends. The real GitHub often does that."""
    def in_pieces(handler, status, content):
        handler.wfile.write(b"HTTP/1.1 %d OK\r\nTransfer-Encoding: chunked\r\n\r\n" % status)
        for start in range(0, len(content), 1000):
            piece = content[start:start + 1000]
            handler.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece))
        handler.wfile.write(b"0\r\n\r\n")

    def api(handler, method, path, body):
        status, content = net.github(method, path, body)
        if path.endswith("/zip"):
            net.archive = content
            return send(handler, 302, Location=net.location)
        in_pieces(handler, status, content)
    monkeypatch.setattr(net, "api", api)
    monkeypatch.setattr(net, "storage", lambda handler, *_: in_pieces(handler, 200, net.archive))
    assert start() == (0, comment.NEW) and "`busy`" in net.github.comments[0]["body"]


def test_the_place_of_the_archive_without_a_length(net, start, monkeypatch):
    """An answer that only says where to look has no content. So it does not matter if it says how long it is."""
    plain = net.api

    def api(handler, method, path, body):
        if not path.endswith("/zip"):
            return plain(handler, method, path, body)
        net.archive = net.github(method, path, body)[1]
        handler.wfile.write(f"HTTP/1.1 302 Found\r\nLocation: {net.location}\r\n\r\n".encode())
    monkeypatch.setattr(net, "api", api)
    assert start() == (0, comment.NEW)


def test_nobody_answers(net, start, monkeypatch):
    monkeypatch.setattr(socket, "create_connection", lambda *_, **more: (_ for _ in ()).throw(socket.gaierror(-2, "EVIL")))
    assert start() == (1, comment.BAD_ANSWER)


def test_a_mistake_of_our_own_is_not_shown(net, start, monkeypatch):
    """A message of Python could hold a stranger's text, and GitHub obeys some lines."""
    monkeypatch.setattr(comment, "handle", lambda *_: {"a": 1}["\n::error::EVIL"])
    assert start() == (1, talk.BROKEN)


def test_github_stops_the_job(net, start, monkeypatch):
    """Python would print many lines about where it was."""
    def handle(*_):
        raise KeyboardInterrupt("EVIL")
    monkeypatch.setattr(comment, "handle", handle)
    try:
        assert start() == (1, talk.STOPPED)
    except KeyboardInterrupt:  # pytest itself would stop
        pytest.fail("not caught")


@pytest.mark.parametrize("event, code, said", [
    (happened(event="push"), 0, comment.NOT_FROM_PULL), (happened(conclusion="action_required"), 0, comment.NOT_RUN),
    (happened(head_sha="EVIL"), 1, comment.BAD_EVENT), (["EVIL"], 1, comment.BAD_EVENT)])
def test_started_as_a_program(tmp_path, event, code, said):
    """As the action does it, in an empty folder, with "-I". It does not need GitHub to say this."""
    (tmp_path / "event.json").write_text(json.dumps(event))
    (tmp_path / "json.py").write_text("print('EVIL')")
    done = subprocess.run([sys.executable, "-I", Path(talk.__file__)], cwd=tmp_path, text=True, capture_output=True,
                          env={"GITHUB_EVENT_PATH": str(tmp_path / "event.json"), "BUGCHECK_TOKEN": TOKEN, "PATH": os.environ["PATH"]})
    assert (done.returncode, done.stdout, done.stderr) == (code, f"bugcheck: {said}\n", "")


@pytest.mark.parametrize("content", [None, "EVIL", "", "[" * 100_000])
def test_no_event_file(tmp_path, content):
    if content is not None:
        (tmp_path / "event.json").write_text(content)
    done = subprocess.run([sys.executable, "-I", Path(talk.__file__)], cwd=tmp_path, text=True, capture_output=True,
                          env={"GITHUB_EVENT_PATH": str(tmp_path / "event.json"), "BUGCHECK_TOKEN": TOKEN, "PATH": os.environ["PATH"]})
    assert (done.returncode, done.stdout, done.stderr) == (1, f"bugcheck: {comment.BAD_EVENT}\n", "")


def test_the_commit_of_the_tests_is_the_one_of_the_event():
    assert happened()["workflow_run"]["head_sha"] == COMMIT
