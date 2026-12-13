"""HTTP 直链、OpenList/AList v3 及各公开分享接口共用的 HTTP 请求。"""

from __future__ import annotations

import asyncio
import json
import posixpath
import re
from collections import deque
from email.message import Message
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from .._utils import parse_json_like, steamos_ssl_context
from ..errors import (
    CloudError, DirectLinkError, DirectLinkExpiredError, DirectLinkRateLimited,
    LoginExpiredError, ShareAccessDeniedError, ShareNotFoundError,
)
from ..models import CloudCredential, CloudProviderId, DirectLink, LoginState, ShareFile, ShareInfo


def clean_url(url: str) -> str:
    try:
        if not url or re.search(r"[\s\\\x00-\x1f\x7f]", url):
            return ""
        parts = urlsplit(url)
        if (parts.scheme in ("http", "https") and parts.hostname and parts.username is None
                and parts.port != 0 and "%" not in parts.netloc):
            return url
    except ValueError:
        pass
    return ""


def download_url(url: str) -> str:
    if not isinstance(url, str) or not clean_url(url):
        raise DirectLinkError("未获得有效的 HTTP 下载地址，请检查分享权限")
    return url


def share_parts(url: str, password_keys=("pwd",)):
    """兼容粘贴在 URL 后面的中文提取码说明。"""
    head = re.split(r"[\s，,（【]|(?=提取码)", url.strip(), maxsplit=1)[0]
    parts = urlsplit(clean_url(head))
    query = parse_qs(parts.query)
    for key in password_keys:
        if query.get(key):
            return parts, query[key][0]
    note = re.search(r"提取码\s*[:：]?\s*([A-Za-z0-9]{4})(?![A-Za-z0-9])", url)
    return parts, note[1] if note else ""


def _origin(url):
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)


class _Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = download_url(newurl)
        result = super().redirect_request(req, fp, code, msg, headers, target)
        if result:
            if req.get_method() == "HEAD":
                result.method = "HEAD"
            if _origin(req.full_url) != _origin(target):
                result.headers = {k: v for k, v in result.headers.items()
                                  if k.lower() in {"range", "user-agent", "accept"}}
        return result


def _open(request):
    opener = build_opener(HTTPSHandler(context=steamos_ssl_context()), _Redirect())
    return opener.open(request, timeout=20)


def _check_verification(service, message):
    text = str(message).lower()
    if any(s in text for s in ("captcha", "验证码", "安全验证", "人机", "风控", "verification",
                               "验证后", "需要验证", "完成验证", "请验证", "滑块")):
        raise DirectLinkError(f"{service} 需要验证，请在官方网页完成验证后重试")


def _check_error(service, status, message, *, login=False):
    text = str(message).lower()
    _check_verification(service, text)
    if status == "429" or any(s in text for s in ("频繁", "限流", "too many requests")):
        raise DirectLinkRateLimited(f"{service} 请求过于频繁，请稍后重试")
    if status == "5103" or any(s in text for s in (
        "提取码", "分享码错误", "密码", "访问码", "passcode", "password", "access code",
    )):
        raise ShareAccessDeniedError(f"{service} 提取码错误或缺失，请核对访问权限")
    if (login and status in ("401", "403")) or any(s in text for s in (
        "登录", "未授权", "unauthorized", "login", "invalid token", "token expired",
    )):
        raise LoginExpiredError(f"{service} 登录已过期，请重新登录")
    if status in ("404", "410") or any(s in text for s in (
        "失效", "过期", "不存在", "已取消", "已删除", "expired", "not found", "取消分享",
    )):
        raise ShareNotFoundError(f"{service} 分享不存在或已失效")
    if status in ("401", "403") or "无权限" in text:
        raise ShareAccessDeniedError(f"{service} 无权访问该分享，请检查权限")
    raise DirectLinkError(f"{service} 请求失败（{status}），请检查分享或稍后重试")


def _request_json(service, request, login):
    status = ""
    try:
        try:
            response = _open(request)
        except HTTPError as exc:
            status = str(exc.code)
            response = exc
        with response:
            body = response.read(16 * 1024 * 1024).decode("utf-8-sig", "replace")
        result = parse_json_like(body)
    except (OSError, HTTPException, ValueError) as exc:
        raise DirectLinkError(f"{service} 网络或响应异常，请稍后重试") from exc
    # Some APIs return HTTP 200 and a verification notice in the task or file metadata.
    data = result.get("data")
    message = " ".join(str(obj[k]) for obj in (result, data) if isinstance(obj, dict)
                       for k in ("message", "msg", "error", "notice") if obj.get(k))
    _check_verification(service, message)
    for key in ("status", "code", "errno"):
        code = str(result.get(key, ""))
        if not status and code not in ("", "0", "200", "ok", "success"):
            status = code
    if status or not result or result.get("success") is False or result.get("error") or (
        message and not any(k in result for k in ("data", "file", "aaData", "downurl", "url"))
    ):
        _check_error(service, status or "响应异常", message or body[:1024], login=login)
    return result


async def request_json(service, url, headers, *, query=None, payload=None, login=False):
    if query:
        url += "?" + urlencode(query)
    req = Request(url, headers=headers)
    if payload is not None:
        req.data = json.dumps(payload).encode()
        req.add_header("Content-Type", "application/json")
    return await asyncio.to_thread(_request_json, service, req, login)


async def recover_file(provider, credential, share_url, access_code, file_id):
    """队列重启后按下载计划的目录上限重新定位嵌套文件。"""
    if not share_url:
        raise DirectLinkExpiredError("分享信息已过期，请重新解析分享")
    info = await provider.resolve_share(share_url, credential, access_code=access_code)
    pending = deque([("", 0)])
    visited = set()
    while pending:
        folder, depth = pending.popleft()
        entries = info.files if not folder else await provider.list_share_files(
            info.share_id, credential, folder_id=folder, access_code=info.access_code,
        )
        if any(not entry.is_directory and entry.file_id == file_id for entry in entries):
            return info.share_id
        for entry in entries:
            if not entry.is_directory or depth >= 4 or entry.file_id in visited or len(visited) >= 40:
                continue
            visited.add(entry.file_id)
            pending.append((entry.file_id, depth + 1))
    raise ShareNotFoundError("未在分享中找到该文件，请重新解析分享")


def _base_url(credential):
    base = str(credential.raw_extra.get("alist_url") or "").strip().rstrip("/")
    if base and (not clean_url(base) or urlsplit(base).query or urlsplit(base).fragment):
        raise DirectLinkError("OpenList 地址无效，请填写不含账号密码或查询参数的 HTTP 地址")
    return base


def _headers(credential, url, *, api=False):
    base = _base_url(credential)
    if api:
        # Inferring OpenList endpoints without an explicit alist_url must never forward stored AList secrets.
        if not base or _origin(url) != _origin(base):
            return {}, ""
    elif base and _origin(url) != _origin(base):
        return {}, ""
    headers = dict(credential.raw_extra.get("headers") or credential.raw_extra.get("custom_headers") or {})
    if api and credential.access_token:
        headers["Authorization"] = credential.access_token
    cookie = credential.cookie
    if any(re.search(r"[\r\n]", str(value)) for value in [*headers, *headers.values(), cookie]):
        raise DirectLinkError("自定义请求头含非法换行")
    return headers, cookie


def _alist_path(url, credential):
    parsed = urlsplit(url)
    base = _base_url(credential)
    path = parsed.path
    if base:
        prefix = urlsplit(base).path
        if _origin(url) != _origin(base) or (path != prefix and not path.startswith(prefix + "/")):
            return "", ""
        path = path[len(prefix):]
    if path.startswith("/d/"):
        return "", ""
    if path in ("/api/public/settings", "/api/fs/get", "/api/fs/list"):
        path = parse_qs(parsed.query).get("path", ["/"])[0]
    elif path.startswith("/s/"):
        path = unquote(path[2:])
    elif base and not posixpath.splitext(path)[1]:
        path = unquote(path)
    else:
        return "", ""
    return base or f"{parsed.scheme}://{parsed.netloc}", "/" + path.strip("/")


def _probe(url, headers, *, reject_html: bool = False):
    for method in ("HEAD", "GET"):
        req = Request(quote(url, safe=":/?&=#%+!$'()*,;@[]~-"), headers=headers, method=method)
        if method == "GET":
            req.add_header("Range", "bytes=0-0")
        try:
            with _open(req) as response:
                meta = response.headers
                break
        except HTTPError as exc:
            exc.close()
            if method == "HEAD" and exc.code in (405, 501):
                continue
            _check_error("HTTP", str(exc.code), "", login=exc.code == 401 and bool(
                req.has_header("Authorization") or req.has_header("Cookie")
            ))
        except (OSError, HTTPException, ValueError) as exc:
            raise DirectLinkError("HTTP 文件探测失败，请检查地址和网络") from exc
    if reject_html and "text/html" in str(meta.get("Content-Type", "") or "").lower():
        raise ShareNotFoundError("链接返回网页而非可下载文件，请检查地址")
    message = Message()
    message["Content-Disposition"] = meta.get("Content-Disposition", "")
    name = message.get_filename() or unquote(urlsplit(url).path)
    name = re.split(r"[/\\]", name)[-1].strip()
    if name in ("", ".", "..") or re.search(r"[\x00-\x1f\x7f]", name):
        name = "download"
    content_range = meta.get("Content-Range", "")
    total = content_range.rpartition("/")[2] if content_range else meta.get("Content-Length", "")
    size = int(total) if total.isdecimal() else 0
    return ShareFile(url, name, size, False)


class DirectHttpProvider:
    provider_id = CloudProviderId.DIRECT
    requires_auth = False

    def __init__(self):
        self._share_contexts = {}

    def parse_share_url(self, url: str) -> tuple[str, str]:
        url = clean_url(url.strip())
        params = parse_qs(urlsplit(url).query)
        return url, (params.get("pwd") or params.get("password") or [""])[0]

    async def _api(self, base, credential, endpoint, payload=None):
        headers, cookie = _headers(credential, base, api=True)
        if cookie:
            headers["Cookie"] = cookie
        result = await request_json("OpenList", base + "/api/" + endpoint, headers,
                                    payload=payload, login=bool(credential.access_token))
        data = result.get("data")
        if not isinstance(data, dict):
            raise DirectLinkError("OpenList 返回的文件信息无效")
        return data

    async def check_login(self, credential: CloudCredential) -> LoginState:
        try:
            base = _base_url(credential)
            if not base:
                return LoginState(True, "HTTP / OpenList 直链", "无需登录，支持直链与 OpenList/AList")
            await self._api(base, credential, "public/settings")
            return LoginState(True, base, "OpenList 连接正常")
        except CloudError as exc:
            return LoginState(False, message=str(exc))

    async def refresh_credential(self, credential: CloudCredential) -> CloudCredential:
        return credential

    async def resolve_share(self, url: str, credential: CloudCredential, *,
                            access_code: str = "", root_dir_id: str = "") -> ShareInfo:
        url, password = self.parse_share_url(url)
        if not url:
            raise ShareNotFoundError("需要不含账号密码的 HTTP 或 HTTPS 文件地址")
        password = access_code or password
        base, path = _alist_path(url, credential)
        if not base:
            headers, cookie = _headers(credential, url)
            if cookie:
                headers["Cookie"] = cookie
            file = await asyncio.to_thread(_probe, url, headers)
            return ShareInfo(self.provider_id, url, url, password, file.name, [file])

        inferred_s = not _base_url(credential) and urlsplit(url).path.startswith("/s/")
        path = root_dir_id or path
        try:
            data = await self._api(base, credential, "fs/get", {"path": path, "password": password})
        except (DirectLinkError, ShareNotFoundError):
            # Static HTTP hosts serving /s/<archive>.zip return HTML/404 for AList /api/fs/get; fall back to HTTP probe.
            if not inferred_s or root_dir_id:
                raise
            headers, cookie = _headers(credential, url)
            if cookie:
                headers["Cookie"] = cookie
            file = await asyncio.to_thread(_probe, url, headers, reject_html=True)
            self._share_contexts[url] = {"alist_url": "", "rel_path": "", "password": password, "raw_urls": {}}
            return ShareInfo(self.provider_id, url, url, password, file.name, [file])
        ctx = {"alist_url": base, "rel_path": path, "password": password, "raw_urls": {}}
        self._share_contexts[url] = ctx
        title = data.get("name") or posixpath.basename(path) or "OpenList"
        if data.get("is_dir"):
            files = await self.list_share_files(url, credential)
        else:
            ctx["raw_urls"][path] = data.get("raw_url")
            files = [ShareFile(path, title, int(data.get("size") or 0), False)]
        return ShareInfo(self.provider_id, path, url, password, title, files)

    async def list_share_files(self, share_id: str, credential: CloudCredential, *,
                               folder_id: str = "", share_code: str = "",
                               access_code: str = "") -> list[ShareFile]:
        ctx = self._share_contexts.get(share_id)
        if not ctx:
            return (await self.resolve_share(share_id, credential, access_code=access_code,
                                             root_dir_id=folder_id)).files
        path = folder_id or ctx["rel_path"]
        data = await self._api(ctx["alist_url"], credential, "fs/list", {
            "path": path, "password": access_code or ctx["password"],
            "page": 1, "per_page": 0, "refresh": False,
        })
        files = []
        for item in data.get("content") or []:
            name = item["name"]
            if not name or "/" in name or name in (".", "..") or "\\" in name:
                raise DirectLinkError("OpenList 返回了不安全的文件名")
            fid = posixpath.join(path, name)
            ctx["raw_urls"][fid] = item.get("raw_url")
            files.append(ShareFile(fid, name, int(item.get("size") or 0), bool(item.get("is_dir"))))
        return files

    async def _link(self, file_id, share_id, credential, share_url, access_code, refresh):
        source, password = self.parse_share_url(share_url or share_id)
        ctx = self._share_contexts.get(share_id)
        if ctx:
            base, password = ctx["alist_url"], ctx["password"]
        else:
            base, _ = _alist_path(source, credential)
        if base:
            url = ctx["raw_urls"].get(file_id) if ctx and not refresh else None
            if not url:
                inferred_s = not _base_url(credential) and urlsplit(source or share_id).path.startswith("/s/")
                try:
                    data = await self._api(base, credential, "fs/get", {
                        "path": file_id, "password": access_code or password,
                    })
                    url = data.get("raw_url")
                except (DirectLinkError, ShareNotFoundError):
                    if not inferred_s or not (source or share_id).startswith(("http://", "https://")):
                        raise
                    target_url = download_url(source or share_id)
                    probe_headers, probe_cookie = _headers(credential, target_url)
                    if probe_cookie:
                        probe_headers["Cookie"] = probe_cookie
                    await asyncio.to_thread(_probe, target_url, probe_headers, reject_html=True)
                    url = target_url
                    base = ""
                if ctx and base:
                    ctx["raw_urls"][file_id] = url
            if base and url:
                url = urljoin(base + "/", url)
        else:
            url = source or file_id
        url = download_url(url)
        headers, cookie = _headers(credential, url)
        return DirectLink(url, headers=headers, cookie=cookie)

    async def fetch_direct_link(self, file_id: str, share_id: str, credential: CloudCredential, *,
                                share_url: str = "", access_code: str = "") -> DirectLink:
        return await self._link(file_id, share_id, credential, share_url, access_code, False)

    async def refresh_direct_link(self, file_id: str, share_id: str, credential: CloudCredential, *,
                                  share_url: str = "", access_code: str = "") -> DirectLink:
        return await self._link(file_id, share_id, credential, share_url, access_code, True)
