"""123 云盘公开分享。"""

from __future__ import annotations

import asyncio
import base64
import binascii
import re
from urllib.parse import parse_qs, urlsplit

from ..direct.provider import download_url, recover_file, request_json, share_parts
from ..errors import CloudError, DirectLinkError, LoginExpiredError, ShareNotFoundError
from ..models import CloudCredential, CloudProviderId, DirectLink, LoginState, ShareFile, ShareInfo

_HOSTS = {
    "123pan.com", "www.123pan.com",
    "123pan.cn", "www.123pan.cn",
    "123684.com", "www.123684.com",
    "123865.com", "www.123865.com",
    "123912.com", "www.123912.com",
}
_HOME = "https://www.123pan.com/"
_API = _HOME + "b/api/share/"


def _headers(credential):
    headers = {"Referer": _HOME, "Platform": "web"}
    if credential.access_token:
        token = credential.access_token
        headers["Authorization"] = token if token.lower().startswith("bearer ") else "Bearer " + token
    if credential.cookie:
        headers["Cookie"] = credential.cookie
    return headers


def _cdn_url(url):
    params = parse_qs(urlsplit(download_url(url)).query, keep_blank_values=True).get("params")
    if not params:
        return url
    encoded = params[0].replace(" ", "+")
    try:
        decoded = base64.b64decode(encoded + "=" * (-len(encoded) % 4),
                                   altchars=b"-_", validate=True).decode()
    except (ValueError, binascii.Error) as exc:
        raise DirectLinkError("123 云盘下载地址编码无效，请重新获取直链") from exc
    if urlsplit(download_url(decoded)).scheme != "https":
        raise DirectLinkError("123 云盘未返回有效的 HTTPS 下载地址")
    return decoded


class Pan123Provider:
    provider_id = CloudProviderId.PAN123
    requires_auth = False

    def __init__(self):
        self._share_contexts = {}
        self._recovery_lock = asyncio.Lock()

    def parse_share_url(self, url: str) -> tuple[str, str]:
        parts, pwd = share_parts(url)
        match = re.fullmatch(r"/s/([\w-]+)(?:\.html)?/?", parts.path, re.ASCII)
        if not match or parts.hostname not in _HOSTS:
            return "", ""
        return match[1], pwd

    async def check_login(self, credential: CloudCredential) -> LoginState:
        if not credential.access_token:
            return LoginState(True, "123云盘公开分享", "支持公开分享免登录解析")
        try:
            result = await request_json("123云盘", "https://open-api.123pan.com/api/v1/user/info",
                                        _headers(credential), login=True)
        except CloudError as exc:
            return LoginState(False, message=str(exc))
        user = result.get("data") or {}
        name = user.get("nickname") or user.get("Nickname") or credential.account_name or "123云盘"
        return LoginState(bool(user), name, "已登录" if user else "请更新访问令牌")

    async def refresh_credential(self, credential: CloudCredential) -> CloudCredential:
        if credential.access_token:
            raise LoginExpiredError("请更新 123 云盘访问令牌")
        return credential

    async def resolve_share(self, url: str, credential: CloudCredential, *,
                            access_code: str = "", root_dir_id: str = "") -> ShareInfo:
        key, pwd = self.parse_share_url(url)
        if not key:
            raise ShareNotFoundError("无效的 123 云盘分享地址")
        pwd = access_code or pwd
        ctx = {"ShareKey": key, "password": pwd, "files": {}, "title": key}
        self._share_contexts[key] = ctx
        files = await self.list_share_files(key, credential, folder_id=root_dir_id)
        return ShareInfo(self.provider_id, key, key, pwd, ctx["title"], files)

    async def list_share_files(self, share_id: str, credential: CloudCredential, *,
                               folder_id: str = "", share_code: str = "",
                               access_code: str = "") -> list[ShareFile]:
        ctx = self._share_contexts.setdefault(share_id, {
            "ShareKey": share_code or share_id, "password": access_code, "files": {},
        })
        query = {"shareKey": ctx["ShareKey"], "SharePwd": access_code or ctx["password"],
                 "ParentFileId": folder_id or "0", "limit": 100, "next": 1}
        files = []
        seen = set()
        for page in range(1, 1001):
            result = await request_json("123云盘", _API + "get", _headers(credential),
                                        query={**query, "Page": page}, login=bool(credential.access_token))
            data = result.get("data") or {}
            if data.get("ShareName"):
                ctx["title"] = data["ShareName"]
            items = data.get("InfoList")
            if not isinstance(items, list):
                raise DirectLinkError("123 云盘未返回目录列表")
            previous = len(files)
            for item in items:
                fid = item.get("FileId", item.get("FileID"))
                if fid is None or str(fid) in seen:
                    continue
                seen.add(str(fid))
                size = int(item.get("Size") or 0)
                directory = str(item.get("Type", 0)) == "1"
                files.append(ShareFile(str(fid), item["FileName"], size, directory))
                if not directory:
                    ctx["files"][str(fid)] = {
                        "ShareKey": ctx["ShareKey"], "FileID": fid, "Size": size,
                        "S3keyFlag": item.get("S3KeyFlag") or item.get("S3keyFlag") or "",
                        "Etag": item.get("Etag") or item.get("ETag") or "",
                    }
            cursor = data.get("Next")
            if not items or cursor in (None, "", "-1", -1):
                return files
            if len(files) == previous:
                break
            query["next"] = cursor
        raise DirectLinkError("123 云盘目录分页异常，请选择子目录后重试")

    async def fetch_direct_link(self, file_id: str, share_id: str, credential: CloudCredential, *,
                                share_url: str = "", access_code: str = "") -> DirectLink:
        async with self._recovery_lock:
            ctx = self._share_contexts.get(share_id)
            if not ctx or file_id not in ctx["files"]:
                key = await recover_file(self, credential, share_url or _HOME + "s/" + share_id,
                                         access_code, file_id)
                ctx = self._share_contexts[key]
        result = await request_json("123云盘", _API + "download/info", _headers(credential),
                                    payload=ctx["files"][file_id], login=bool(credential.access_token))
        data = result.get("data") or result
        return DirectLink(_cdn_url(data.get("DownloadURL") or data.get("DownloadUrl")),
                          headers={"Referer": _HOME})

    async def refresh_direct_link(self, file_id: str, share_id: str, credential: CloudCredential, *,
                                  share_url: str = "", access_code: str = "") -> DirectLink:
        return await self.fetch_direct_link(file_id, share_id, credential, share_url=share_url,
                                            access_code=access_code)
