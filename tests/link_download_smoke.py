"""Offline direct download tests; fake DNS/HTTP sockets, never access the network."""
import io
import ipaddress
import socket
import tempfile
from pathlib import Path
from unittest.mock import patch

from app import link_download as ld

PUBLIC = "93.184.216.34"
PUBLIC2 = "1.1.1.1"
HOST = "files.example"
URL = "https://" + HOST + "/download.apk"
BODY = b"PK\x03\x04" + b"A" * 9000
ETAG = '"abc-r1"'
calls = []
lookups = []
routes = {}
addresses = {}
sockets = []


def dns(host, port, **kwargs):
    lookups.append((host, port))
    result = []
    for address in addresses.get(host, [PUBLIC]):
        ip = ipaddress.ip_address(address)
        if ip.version == 6:
            result.append((socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, port, 0, 0)))
        else:
            result.append((socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, port)))
    return result


class FakeSocket:
    def __init__(self, host, scheme, candidates):
        self.host = host
        self.scheme = scheme
        self.candidates = candidates
        self.request = bytearray()
        self.closed = False

    def sendall(self, data):
        self.request.extend(data)

    def makefile(self, mode, *args, **kwargs):
        lines = self.request.decode("ascii").split("\r\n")
        _, target, _ = lines[0].split()
        headers = dict((k.lower(), v.strip()) for k, v in (line.split(":", 1) for line in lines[1:] if ":" in line))
        calls.append((self.host, target, headers, self.candidates, self.scheme))
        response = routes[(self.host, target)]
        return io.BytesIO(response(headers) if callable(response) else response)

    def close(self):
        self.closed = True


def connect(scheme, host, candidates, timeout, deadline):
    sock = FakeSocket(host, scheme, candidates)
    sockets.append(sock)
    return sock


def http(status=200, body=b"", **headers):
    lines = [f"HTTP/1.1 {status} OK", "Connection: close"]
    for key, value in headers.items():
        lines.append(key.replace("_", "-") + ": " + str(value))
    return ("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + body


def file_server(headers, body=BODY, etag=ETAG, ctype="application/octet-stream", support_range=True):
    req = headers.get("range")
    extra = dict(Content_Type=ctype, ETag=etag)
    if req and support_range:
        m = req.removeprefix("bytes=").split("-")
        start = int(m[0])
        end = min(int(m[1]) if m[1] else len(body) - 1, len(body) - 1)
        assert start <= end
        data = body[start:end + 1]
        return http(206, data, Content_Range=f"bytes {start}-{end}/{len(body)}",
                    Content_Length=len(data), **extra)
    return http(200, body, Content_Length=len(body), **extra)


def reject(fn, fragment=None):
    try:
        fn()
    except ld.LinkDownloadError as exc:
        if fragment:
            assert fragment in str(exc), str(exc)
    else:
        raise AssertionError("expected LinkDownloadError")


def check_tls_pinning():
    events = []
    class TLSock:
        def __init__(self, family, kind, proto):
            events.append(("socket", family, kind, proto))
        def settimeout(self, timeout):
            events.append(("timeout", timeout))
        def connect(self, addr):
            self.addr = addr
            events.append(("connect", addr))
        def getpeername(self):
            return self.addr
        def close(self):
            events.append(("close",))
    class Context:
        def wrap_socket(self, sock, *, server_hostname):
            events.append(("sni", server_hostname))
            return sock
    with patch.object(ld.socket, "socket", TLSock), patch.object(ld.ssl, "create_default_context", return_value=Context()) as ctx:
        import time
        conn = ld._connect("https", HOST, [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, (PUBLIC, 443))], 10, time.monotonic() + 5)
        assert ("connect", (PUBLIC, 443)) in events
        assert ("sni", HOST) in events and ctx.call_count == 1
        conn.close()


check_tls_pinning()
with tempfile.TemporaryDirectory() as directory, patch.object(ld.socket, "getaddrinfo", dns), patch.object(ld, "_connect", connect):
    part = Path(directory) / "job.part"
    # Literal and DNS-based SSRF, including public host with a private alternate.
    for url in ("file:///etc/passwd", "ftp://files.example/file", "https://u:p@files.example/file",
                "http://localhost/file", "http://127.0.0.1/file", "http://169.254.169.254/latest",
                "http://10.0.0.1/file", "https://[::1]/file", "https://[::ffff:127.0.0.1]/file",
                "https://[64:ff9b::a00:1]/file", "http://files.example:8080/file",
                "https://files.example\\@evil.example/file", "https://files.example/\r\nfoo"):
        reject(lambda: ld.probe(url))
    for ip in ("192.168.1.2", "100.64.5.1", "224.0.0.1", "fc00::1", "::1"):
        addresses[HOST] = [ip]
        reject(lambda: ld.probe(URL), "非公网")
    addresses[HOST] = [PUBLIC, "192.168.1.1"]
    reject(lambda: ld.probe(URL), "非公网")
    assert not calls
    # Synthetic Fake-IP must never be connected to. Only an all-Fake-IP
    # answer uses verified encrypted DNS; the real result must still be public.
    addresses[HOST]=["198.18.0.1"]
    key=("cloudflare-dns.com","/dns-query?name=files.example&type=A")
    data=b'{"Status":0,"Answer":[{"type":1,"data":"93.184.216.34"}]}'
    routes[key]=http(200,data,Content_Length=len(data))
    assert ld._resolve(HOST,443)[0][3]==(PUBLIC,443)
    assert calls[-1][0]=="cloudflare-dns.com" and calls[-1][3][0][3]==("1.1.1.1",443)
    data=b'{"Status":0,"Answer":[{"type":1,"data":"192.168.1.5"}]}'
    routes[key]=http(200,data,Content_Length=len(data))
    reject(lambda:ld._resolve(HOST,443),"非公网")
    addresses[HOST]=["198.18.0.1","192.168.1.5"]
    previous=len(calls)
    reject(lambda:ld._resolve(HOST,443),"非公网")
    assert len(calls)==previous
    calls.clear()
    addresses[HOST] = [PUBLIC]
    addresses["internal.example"] = ["10.1.2.3"]
    routes[(HOST, "/download.apk")] = http(302, Location="https://internal.example/secret")
    reject(lambda: ld.probe(URL), "非公网")
    assert len(calls) == 1 and calls[-1][0] == HOST
    routes[(HOST, "/download.apk")] = http(302, Location="http://cdn.example/download.apk")
    reject(lambda: ld.probe(URL), "降级")
    routes[(HOST, "/download.apk")] = http(302, Location="https://cdn.example/media/%E6%96%87.apk")
    addresses["cdn.example"] = [PUBLIC2]
    routes[("cdn.example", "/media/%E6%96%87.apk")] = file_server
    info = ld.probe(URL)
    assert info["url"] == URL and info["name"].endswith(".apk") and info["size"] == len(BODY) and info["kind"] == "files"
    assert calls[-1][3][0][3] == (PUBLIC2, 443)
    assert calls[-1][2]["host"] == "cdn.example"
    assert sockets[-1].closed
    # Direct probe limits/detection.
    routes[(HOST, "/download.apk")] = file_server
    info = ld.probe(URL)
    assert info["etag"] == ETAG and info["size"] == len(BODY)
    reject(lambda: ld.probe(URL, max_bytes=50), "大小限制")
    routes[(HOST, "/download.apk")] = http(200, b"<html>sorry</html>", Content_Type="application/octet-stream")
    reject(lambda: ld.probe(URL), "网页")
    routes[(HOST, "/download.apk")] = http(200, b"abc", Content_Type="text/html")
    reject(lambda: ld.probe(URL), "网页")
    routes[(HOST, "/download.apk")] = http(200, b"#EXTM3U\nabc", Content_Type="application/octet-stream")
    reject(lambda: ld.probe(URL), "播放清单")
    routes[(HOST, "/download.apk")] = http(200, b"abc", Content_Type="application/octet-stream",
        Content_Disposition="attachment; filename*=UTF-8''..%2FCON.mp4", Content_Length=3)
    renamed = ld.probe(URL)
    assert "/" not in renamed["name"] and renamed["kind"] == "videos"
    # Explicit direct text documents remain ordinary files; an untyped web
    # endpoint returning text or an HTML-named response is not a direct file.
    text_body=b'{"hello": "world"}'
    routes[(HOST, "/data.json")] = http(200, text_body, Content_Type="application/json", Content_Length=len(text_body))
    json_info=ld.probe("https://"+HOST+"/data.json")
    assert json_info["kind"]=="files" and json_info["name"]=="data.json"
    assert ld.download(json_info,part)==len(text_body) and part.read_bytes()==text_body
    routes[(HOST, "/config.yaml")] = http(200, b"key: value", Content_Type="text/plain", Content_Length=10)
    assert ld.probe("https://"+HOST+"/config.yaml")["kind"]=="files"
    routes[(HOST, "/some-file")] = http(200, b"hello", Content_Type="text/plain", Content_Length=5,
        Content_Disposition="attachment; filename=readme.txt")
    assert ld.probe("https://"+HOST+"/some-file")["name"]=="readme.txt"
    routes[(HOST, "/page")] = http(200,b"hello",Content_Type="text/plain",Content_Length=5)
    reject(lambda:ld.probe("https://"+HOST+"/page"),"正文")
    part.unlink(missing_ok=True)
    routes[(HOST, "/download.apk")] = file_server
    # Resume after a caller aborts, verify exact bytes, progress and pinning.
    class Paused(Exception):
        pass
    def pause(done, total):
        if done:
            raise Paused()
    try:
        ld.download(info, part, progress=pause)
    except Paused:
        pass
    else:
        raise AssertionError("expected pause")
    original_part = part.read_bytes()
    assert BODY.startswith(original_part) and 0 < len(original_part) < len(BODY)
    callback = []
    count = ld.download(info, part, progress=lambda done, total: callback.append((done, total)))
    assert count == len(BODY) and part.read_bytes() == BODY
    assert calls[-1][2]["range"] == f"bytes={len(original_part)}-"
    assert calls[-1][2]["if-range"] == ETAG
    assert callback[-1] == (len(BODY), len(BODY))
    # A server ignoring Range must restart, not append.
    routes[(HOST, "/download.apk")] = lambda headers: file_server(headers, support_range=False)
    part.write_bytes(BODY[:100])
    assert ld.download(info, part) == len(BODY) and part.read_bytes() == BODY
    # Changed validators / misaligned ranges must fail retaining existing partial.
    part.write_bytes(BODY[:100])
    routes[(HOST, "/download.apk")] = lambda headers: file_server(headers, etag='"new"')
    reject(lambda: ld.download(info, part), "变化")
    assert part.read_bytes() == BODY[:100]
    routes[(HOST, "/download.apk")] = http(206, b"123", ETag=ETAG, Content_Range="bytes 99-101/9004", Content_Length=3)
    reject(lambda: ld.download(info, part), "范围")
    # Without validators, existing bytes cannot be trusted and are replaced.
    no_validator = dict(info, etag="", last_modified="")
    routes[(HOST, "/download.apk")] = lambda headers: file_server(headers, etag="")
    part.write_bytes(b"wrong")
    assert ld.download(no_validator, part) == len(BODY) and part.read_bytes() == BODY
    assert "range" not in calls[-1][2]
    # Unknown Content-Length still cannot grow without bounds. Also reject
    # unsafe partial paths and encoded HTML.
    routes[(HOST, "/download.apk")] = http(200, BODY, Content_Type="application/octet-stream")
    unknown = ld.probe(URL)
    assert unknown["size"] == 0
    reject(lambda: ld.download(unknown, part, max_bytes=5000), "大小")
    assert part.stat().st_size <= 5000
    outside = Path(directory) / "outside"
    outside.write_bytes(b"untouched")
    part.unlink()
    part.symlink_to(outside)
    reject(lambda: ld.download(unknown, part), "临时文件")
    assert outside.read_bytes() == b"untouched"
    # Redirect loop bounded; no untested real requests.
    routes[(HOST, "/download.apk")] = http(302, Location=URL)
    before = len(calls)
    reject(lambda: ld.probe(URL), "重定向")
    assert len(calls) - before == ld.MAX_REDIRECTS + 1

print("PASS: public DNS pinning, TLS hostname, SSRF/redirect protections, bounded probe, safe classification, streaming limits, resume/validators, cancellation and temporary-path safety")
