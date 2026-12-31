"""Safe public HTTP(S) attachment downloader; no proxies, login, or page extraction.

Blocking API: call probe/download in a worker thread. The progress callback may
raise the caller's pause/cancellation exception; the partial file is retained.
Only caller-generated partial paths should be passed here.
"""
import email.message
import http.client
import ipaddress
import json
import mimetypes
import os
import re
import socket
import ssl
import stat
import time
import unicodedata
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

DEFAULT_MAX_BYTES = 4 * 1024**3
MAX_REDIRECTS = 5
CHUNK = 64 * 1024
SNIFF = 4096
_USER_AGENT = "TG-Hub/1 (public attachment downloader)"
_BAD_TEXT = {"text/html", "application/xhtml+xml", "application/dash+xml",
             "application/vnd.apple.mpegurl", "application/x-mpegurl", "audio/mpegurl",
             "audio/x-mpegurl"}
_BAD_SUFFIXES = {".html", ".htm", ".xhtml", ".m3u", ".m3u8", ".mpd"}
_TEXT_SUFFIXES = {".txt", ".text", ".json", ".jsonl", ".ndjson", ".yaml", ".yml",
                  ".xml", ".svg", ".rss", ".atom", ".md", ".markdown", ".csv", ".tsv",
                  ".toml", ".ini", ".conf", ".cfg", ".log", ".ass", ".srt", ".vtt",
                  ".py", ".sh", ".bat", ".ps1", ".js", ".mjs", ".ts", ".css",
                  ".sql", ".properties", ".rst", ".po", ".diff", ".patch", ".list"}
_TEXT_MIMES = {"application/json", "application/xml", "application/javascript",
               "application/x-javascript", "application/yaml", "application/x-yaml"}
# Reject IPv6 transition/translation ranges that may embed another IP.
_BAD_V6 = tuple(ipaddress.ip_network(x) for x in
                ("2001::/32", "2002::/16", "64:ff9b::/96", "64:ff9b:1::/48"))
_GLOBAL_V6 = ipaddress.ip_network("2000::/3")


class LinkDownloadError(ValueError):
    """User-visible, URL/credential-free error."""


def _public_ip(address):
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local or ip.is_unspecified:
        return False
    if ip.version == 6:
        if ip.ipv4_mapped or ip.is_site_local or ip not in _GLOBAL_V6 or any(ip in n for n in _BAD_V6):
            return False
    return True


def _url(value):
    if not isinstance(value, str) or not (1 <= len(value) <= 4096):
        raise LinkDownloadError("链接无效或过长")
    if any(ord(c) <= 32 or ord(c) == 127 or c == "\\" for c in value):
        raise LinkDownloadError("链接包含无效字符")
    try:
        u = urlsplit(value)
        host = u.hostname
        port = u.port
    except ValueError:
        raise LinkDownloadError("链接格式无效") from None
    if u.scheme not in ("http", "https") or not host or u.username is not None or u.password is not None:
        raise LinkDownloadError("仅支持不含登录凭据的 HTTP/HTTPS 公网直链")
    if "%" in host or u.fragment:
        raise LinkDownloadError("链接包含不支持的地址或片段")
    default = 443 if u.scheme == "https" else 80
    if port is not None and port != default:
        raise LinkDownloadError("仅支持标准 HTTP/HTTPS 端口")
    host = host.rstrip(".")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        try:
            host = host.encode("idna").decode("ascii").lower()
        except UnicodeError:
            raise LinkDownloadError("域名格式无效") from None
        labels = host.split(".")
        if len(labels) < 2 or len(host) > 253 or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", x) for x in labels):
            raise LinkDownloadError("仅支持公网域名或公网 IP")
    else:
        if not _public_ip(str(ip)):
            raise LinkDownloadError("不允许访问非公网地址")
        host = str(ip)
    path = quote(u.path or "/", safe="/%:@!$&'()*+,;=-._~")
    query = quote(u.query, safe="/%?:@!$&'()*+,;=-._~")
    authority = f"[{host}]" if ":" in host else host
    normalized = urlunsplit((u.scheme, authority, path, query, ""))
    return normalized, u.scheme, host, default, path + ("?" + query if query else "")


_FAKE_RANGE=ipaddress.ip_network("198.18.0.0/15")

def _doh_resolve(host,port):
    # Only used for synthetic Fake-IP answers, never for private/loopback
    # DNS results. The encrypted resolver sees the hostname, not URL paths,
    # query strings, credentials, or content.
    if os.getenv("TG_HUB_PUBLIC_DNS_FALLBACK","1")=="0":
        raise LinkDownloadError("下载域名解析到非公网 Fake-IP，请检查 DNS")
    resolver="cloudflare-dns.com"
    cand=[(socket.AF_INET,socket.SOCK_STREAM,socket.IPPROTO_TCP,("1.1.1.1",443))]
    deadline=time.monotonic()+8
    sock=_connect("https",resolver,cand,5,deadline)
    conn=http.client.HTTPConnection(resolver,port=443,timeout=5);conn.sock=sock
    try:
        conn.request("GET","/dns-query?name="+quote(host,safe="")+"&type=A",headers={"Host":resolver,"Accept":"application/dns-json","Connection":"close"})
        response=conn.getresponse()
        if response.status!=200:raise LinkDownloadError("公网 DNS 查询失败")
        data=response.read(65537)
        if len(data)>65536:raise LinkDownloadError("公网 DNS 响应异常")
        result=json.loads(data)
        if not isinstance(result,dict) or result.get("Status")!=0:raise LinkDownloadError("公网 DNS 未找到下载域名")
        answers=result.get("Answer",[])
        if not isinstance(answers,list) or len(answers)>100:raise LinkDownloadError("公网 DNS 响应异常")
        ips=[x.get("data") for x in answers if isinstance(x,dict) and x.get("type")==1]
        if not ips or any(not isinstance(x,str) or not _public_ip(x) or ipaddress.ip_address(x).version!=4 for x in ips):
            raise LinkDownloadError("公网 DNS 返回非公网或无效地址")
        return [(socket.AF_INET,socket.SOCK_STREAM,socket.IPPROTO_TCP,(ip,port)) for ip in dict.fromkeys(ips)]
    except LinkDownloadError:raise
    except (OSError,http.client.HTTPException,ValueError,TypeError):
        raise LinkDownloadError("公网 DNS 查询失败") from None
    finally:conn.close()

def _resolve(host, port):
    # Resolve exactly once per request/hop. Reject the whole answer set if even
    # one address is unsafe, rather than falling back to a different DNS result.
    try:
        records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    except OSError:
        raise LinkDownloadError("无法解析链接域名") from None
    # Fake-IP is a synthetic mapping, not a valid destination. Resolve an
    # all-Fake-IP answer through verified public DNS and pin the real IP.
    if records and all(r[0]==socket.AF_INET and ipaddress.ip_address(r[4][0]) in _FAKE_RANGE for r in records):
        return _doh_resolve(host,port)
    candidates = []
    for family, kind, proto, _, sockaddr in records:
        if family not in (socket.AF_INET, socket.AF_INET6) or sockaddr[1] != port or not _public_ip(sockaddr[0]):
            raise LinkDownloadError("不允许访问非公网地址")
        if family == socket.AF_INET6 and (len(sockaddr) != 4 or sockaddr[3] != 0):
            raise LinkDownloadError("不允许访问带网络作用域的地址")
        candidate = (family, kind, proto, sockaddr)
        if candidate not in candidates:
            candidates.append(candidate)
    if not candidates:
        raise LinkDownloadError("未找到可用的公网地址")
    return candidates


def _remaining(deadline, timeout):
    left = deadline - time.monotonic()
    if left <= 0:
        raise LinkDownloadError("链接下载超时")
    return min(timeout, left)


def _connect(scheme, host, candidates, timeout, deadline):
    last_tls = False
    for family, kind, proto, sockaddr in candidates:
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(_remaining(deadline, timeout))
            # Numeric sockaddr is pinned; never ask the OS to resolve the host again.
            sock.connect(sockaddr)
            peer = sock.getpeername()
            if ipaddress.ip_address(peer[0]) != ipaddress.ip_address(sockaddr[0]) or peer[1] != sockaddr[1]:
                raise LinkDownloadError("连接地址与校验结果不一致")
            if scheme == "https":
                # Original host, not pinned IP: the default context verifies
                # both the public certificate chain and requested hostname.
                sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
            return sock
        except LinkDownloadError:
            sock.close()
            raise
        except ssl.SSLError:
            last_tls = True
            sock.close()
        except OSError:
            sock.close()
    if last_tls:
        raise LinkDownloadError("HTTPS 证书或安全连接校验失败")
    raise LinkDownloadError("无法连接下载地址")


def _open(url, headers, timeout, deadline):
    for hop in range(MAX_REDIRECTS + 1):
        url, scheme, host, port, target = _url(url)
        candidates = _resolve(host, port)
        sock = _connect(scheme, host, candidates, timeout, deadline)
        conn = http.client.HTTPConnection(host, port=port, timeout=timeout)
        conn.sock = sock
        try:
            conn.request("GET", target, headers={
                "Host": f"[{host}]" if ":" in host else host,
                "User-Agent": _USER_AGENT, "Accept": "*/*",
                "Accept-Encoding": "identity", "Connection": "close", **headers})
            response = conn.getresponse()
        except (OSError, http.client.HTTPException):
            conn.close()
            raise LinkDownloadError("读取下载响应失败") from None
        if response.status not in (301, 302, 303, 307, 308):
            return url, response, conn
        location = response.getheader("Location")
        response.close()
        conn.close()
        if not location or hop >= MAX_REDIRECTS or any(ord(c) <= 32 or ord(c) == 127 or c == "\\" for c in location):
            raise LinkDownloadError("重定向地址无效或次数过多")
        new_url = urljoin(url, location)
        new_url, new_scheme, _, _, _ = _url(new_url)
        if scheme == "https" and new_scheme != "https":
            raise LinkDownloadError("不允许 HTTPS 降级到 HTTP")
        url = new_url
    raise LinkDownloadError("重定向次数过多")


def _read(response, count, deadline, timeout):
    _remaining(deadline, timeout)
    try:
        data = response.read1(count)
    except (OSError, http.client.HTTPException):
        raise LinkDownloadError("下载连接中断，可重试") from None
    _remaining(deadline, timeout)
    return data


def _sample(response, deadline, timeout, max_bytes=SNIFF):
    sample = bytearray()
    limit = min(SNIFF, max_bytes)
    while len(sample) < limit:
        data = _read(response, limit - len(sample), deadline, timeout)
        if not data:
            break
        sample.extend(data)
    return bytes(sample)


def _is_attachment(response):
    return response.getheader("Content-Disposition", "").split(";", 1)[0].strip().lower() == "attachment"


def _assert_file(content_type, data=b"", *, name="", attachment=False):
    if content_type in _BAD_TEXT:
        raise LinkDownloadError("此链接返回网页或播放清单，不是文件直链")
    suffix = Path(name).suffix.lower()
    text_file = suffix in _TEXT_SUFFIXES or attachment
    text_type = (content_type.startswith("text/") or content_type in _TEXT_MIMES
                 or content_type.endswith(("+xml", "+json")))
    if text_type and not text_file and name:
        raise LinkDownloadError("此链接返回网页正文，不是文件直链")
    # Catch HTML/JSON/XML error responses even with misleading binary headers.
    prefix = data[:SNIFF].lstrip(b"\xef\xbb\xbf\x00 \t\r\n").lower()
    if prefix.startswith((b"<!doctype html", b"<html", b"<head", b"<body", b"<script",
                          b"<meta", b"<iframe", b"#extm3u", b"<mpd", b"<!--")):
        raise LinkDownloadError("链接返回网页或播放清单，不是文件直链")
    if prefix.startswith((b"<?xml", b"<svg")) and not text_file:
        raise LinkDownloadError("链接返回 XML 文本，不是文件直链")
    if prefix.startswith((b"{", b"[")) and not text_file:
        # A named JSON file is valid; an unnamed textual JSON error is not.
        try:
            prefix.decode("utf-8")
        except UnicodeError:
            pass
        else:
            if all(c in b"\r\n\t" or c >= 32 for c in prefix):
                raise LinkDownloadError("链接返回 JSON 文本，不是文件直链")


def _length(response):
    raw = response.headers.get_all("Content-Length", [])
    if not raw:
        return None
    # Reject ambiguous headers instead of guessing which value is authoritative.
    if len(raw) != 1 or not re.fullmatch(r"[0-9]{1,20}", raw[0].strip()):
        raise LinkDownloadError("服务器返回无效文件长度")
    return int(raw[0])


def _range(response):
    m = re.fullmatch(r"bytes ([0-9]{1,20})-([0-9]{1,20})/([0-9]{1,20}|\*)",
                     response.getheader("Content-Range", "").strip(), flags=re.I)
    if not m:
        raise LinkDownloadError("服务器返回无效断点范围")
    start, end = int(m[1]), int(m[2])
    total = int(m[3]) if m[3] != "*" else None
    if start > end or (total is not None and end >= total):
        raise LinkDownloadError("服务器返回无效断点范围")
    size = _length(response)
    if size is not None and size != end - start + 1:
        raise LinkDownloadError("断点长度与文件长度不一致")
    return start, end, total


def _content_type(response):
    typ = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
    if response.getheader("Content-Encoding", "").strip().lower() not in ("", "identity"):
        raise LinkDownloadError("服务器返回压缩响应，无法安全校验文件")
    transfer = response.getheader("Transfer-Encoding", "").strip().lower()
    if transfer not in ("", "chunked") or (transfer and response.getheader("Content-Length") is not None):
        raise LinkDownloadError("服务器返回无效传输编码")
    _assert_file(typ)
    return typ


def _name(url, response, typ):
    raw = response.getheader("Content-Disposition", "")
    raw_name = None
    if raw:
        msg = email.message.Message()
        try:
            msg["Content-Disposition"] = raw
            raw_name = msg.get_filename()
        except (TypeError, ValueError, UnicodeError):
            pass
    raw_name = raw_name or unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    value = unicodedata.normalize("NFC", str(raw_name or "download"))
    value = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]', "_", value).strip(". ")
    value = value or "download"
    # Do not permit HTML/active or nonfile text masquerading as an attachment.
    suffix = Path(value).suffix.lower()
    if suffix in _BAD_SUFFIXES:
        raise LinkDownloadError("此链接不是支持的文件类型")
    if not suffix and not raw:
        ext = mimetypes.guess_extension(typ, strict=False) if typ else ""
        value += ext if ext and ext not in _BAD_SUFFIXES else ".bin"
    if value.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL",
                                       *(f"COM{i}" for i in range(1, 10)),
                                       *(f"LPT{i}" for i in range(1, 10))}:
        value = "_" + value
    if len(value.encode("utf-8")) > 180:
        ext = Path(value).suffix[:20]
        stem = value[:-len(Path(value).suffix)] if Path(value).suffix else value
        while len((stem + ext).encode("utf-8")) > 180:
            stem = stem[:-1]
        value = stem + ext
    return value


def _kind(name, typ):
    effective = typ
    if not typ or typ in ("application/octet-stream", "binary/octet-stream", "application/download"):
        effective = mimetypes.guess_type(name, strict=False)[0] or ""
    return {"image": "photos", "video": "videos", "audio": "audios"}.get(effective.split("/", 1)[0], "files")


def _validator(response, name):
    value = response.getheader(name, "").strip()
    if len(value) > 1024 or any(ord(c) < 32 or ord(c) >= 127 for c in value):
        return ""
    return value


def probe(url, *, max_bytes=DEFAULT_MAX_BYTES, timeout=20):
    if max_bytes <= 0 or timeout <= 0:
        raise ValueError("invalid download limit")
    original = _url(url)[0]
    deadline = time.monotonic() + max(timeout, 1) * 3
    final, response, conn = _open(original, {"Range": f"bytes=0-{min(SNIFF, max_bytes) - 1}"}, timeout, deadline)
    try:
        if response.status not in (200, 206):
            raise LinkDownloadError(f"下载服务器返回 HTTP {response.status}")
        typ = _content_type(response)
        if response.status == 206:
            start, end, total = _range(response)
            if start != 0 or end >= min(SNIFF, max_bytes):
                raise LinkDownloadError("服务器返回错误的探测范围")
        else:
            total = _length(response)
        if total is not None and not 0 < total <= max_bytes:
            raise LinkDownloadError("文件为空或超过大小限制")
        data = _sample(response, deadline, timeout, max_bytes)
        if not data:
            raise LinkDownloadError("链接没有可下载的文件内容")
        name = _name(final, response, typ)
        # File evidence is taken from the server's actual filename or a path
        # suffix, not the synthetic extension guessed from MIME alone.
        attachment = _is_attachment(response)
        evidence = name if (Path(unquote(urlsplit(final).path)).suffix or
                            response.getheader("Content-Disposition")) else "download.bin"
        _assert_file(typ, data, name=evidence, attachment=attachment)
        sample_expected = end - start + 1 if response.status == 206 else total
        if sample_expected is not None and len(data) != min(sample_expected, SNIFF, max_bytes):
            raise LinkDownloadError("文件探测响应不完整")
        return {"url": original, "name": name, "size": total or 0, "kind": _kind(name, typ),
                "content_type": typ or "application/octet-stream",
                "etag": _validator(response, "ETag"),
                "last_modified": _validator(response, "Last-Modified")}
    finally:
        response.close()
        conn.close()


def _open_part(part):
    part = Path(part)
    # The caller picks the directory and job-specific name. Never follow an
    # attacker-supplied symlink or modify an existing hard-linked file.
    if not part.is_absolute():
        part = part.absolute()
    if part.parent.resolve() != part.parent or not part.parent.is_dir():
        raise LinkDownloadError("临时文件目录无效")
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    if part.is_symlink():
        raise LinkDownloadError("临时文件异常")
    try:
        fd = os.open(part, flags, 0o600)
    except OSError:
        raise LinkDownloadError("临时文件无法打开") from None
    s = os.fstat(fd)
    if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
        os.close(fd)
        raise LinkDownloadError("临时文件异常")
    return os.fdopen(fd, "r+b")


def download(info, part, *, max_bytes=DEFAULT_MAX_BYTES, progress=lambda done, total: None,
             timeout=20, max_duration=6 * 3600):
    """Write the exact file to part; return actual byte count, never publish it."""
    if max_bytes <= 0 or timeout <= 0 or max_duration <= 0:
        raise ValueError("invalid download limit")
    original = _url(info["url"])[0]
    expected = int(info.get("size") or 0)
    if expected < 0 or expected > max_bytes:
        raise LinkDownloadError("文件超过大小限制")
    etag = str(info.get("etag") or "")
    last_modified = str(info.get("last_modified") or "")
    # A weak ETag cannot validate identical byte ranges. Last-Modified can be
    # used if available, else restart rather than combine unrelated bytes.
    strong_etag = etag if re.fullmatch(r'"[^"\x00-\x20\x7f-\xff]*"', etag) else ""
    if_range = strong_etag or last_modified
    if len(if_range) > 1024 or any(ord(c) < 32 or ord(c) >= 127 for c in if_range):
        if_range = ""
    deadline = time.monotonic() + max_duration
    with _open_part(part) as file:
        offset = file.seek(0, os.SEEK_END)
        if not if_range or offset > max_bytes or (expected and offset >= expected):
            offset = 0
        headers = {"Range": f"bytes={offset}-", "If-Range": if_range} if offset else {}
        progress(offset, expected)
        final, response, conn = _open(original, headers, timeout, deadline)
        try:
            if response.status not in (200, 206):
                raise LinkDownloadError(f"下载服务器返回 HTTP {response.status}")
            typ = _content_type(response)
            response_name = _name(final, response, typ)
            if _kind(response_name, typ) != info.get("kind") or response_name != info.get("name"):
                raise LinkDownloadError("服务器文件已变化，请重新解析链接")
            evidence = response_name if (Path(unquote(urlsplit(final).path)).suffix or
                                         response.getheader("Content-Disposition")) else "download.bin"
            _assert_file(typ, name=evidence, attachment=_is_attachment(response))
            if strong_etag and _validator(response, "ETag") != strong_etag:
                raise LinkDownloadError("服务器文件已变化，请重新解析链接")
            if not strong_etag and last_modified and _validator(response, "Last-Modified") != last_modified:
                raise LinkDownloadError("服务器文件已变化，请重新解析链接")
            if response.status == 206:
                start, end, total = _range(response)
                if start != offset or total is None or end != total - 1:
                    raise LinkDownloadError("服务器返回不完整或错误的断点范围")
                if offset and not if_range:
                    raise LinkDownloadError("无法安全恢复下载")
            else:
                # Range ignored: rewind only after response checks. Never
                # append an entire HTTP 200 body to an existing partial file.
                offset = 0
                total = _length(response)
            if total is not None and not 0 < total <= max_bytes:
                raise LinkDownloadError("文件为空或超过大小限制")
            if expected and total is not None and total != expected:
                raise LinkDownloadError("文件大小已变化，请重新解析链接")
            total = total if total is not None else expected or None
            done = offset
            if total is not None and done > total:
                raise LinkDownloadError("文件大小校验失败")
            sample = b""
            if not offset:
                sample = _sample(response, deadline, timeout, max_bytes)
                if not sample:
                    raise LinkDownloadError("链接没有可下载的文件内容")
                _assert_file(typ, sample, name=evidence, attachment=_is_attachment(response))
            progress(done, total or 0)
            file.seek(offset)
            file.truncate(offset)
            data = sample
            while True:
                if data:
                    if done + len(data) > max_bytes or (total is not None and done + len(data) > total):
                        raise LinkDownloadError("文件超过大小限制或大小校验失败")
                    file.write(data)
                    done += len(data)
                    progress(done, total or 0)
                data = _read(response, CHUNK, deadline, timeout)
                if not data:
                    break
                # Progress before more writes gives callers a responsive
                # chance to stop even if a server sends many chunks.
                progress(done, total or 0)
            if done == 0 or (total is not None and done != total):
                raise LinkDownloadError("文件下载不完整，可重试")
            file.flush()
            os.fsync(file.fileno())
            return done
        finally:
            response.close()
            conn.close()
