"""夸克网盘分享。转存到用户网盘后，刷新直链只查询个人文件。"""

from __future__ import annotations

import asyncio
import re
from urllib.parse import urlsplit

from ..direct.provider import download_url, recover_file, request_json, share_parts
from ..errors import CloudError, DirectLinkError, LoginExpiredError, ShareNotFoundError
from ..models import CloudCredential, CloudProviderId, DirectLink, LoginState, ShareFile, ShareInfo

_API = "https://drive-pc.quark.cn/1/clouddrive/"
_HOME = "https://pan.quark.cn/"
_HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) DeckHarbor", "Referer": _HOME}
_TEMP = "DeckHarbor_tmp"
_COOKIE_HOST_SUFFIXES = ("quark.cn", "uc.cn")


def _is_quark_cookie_url(url: str) -> bool:
    parts = urlsplit(url)
    if parts.scheme.lower() != "https" or not parts.hostname:
        return False
    host = parts.hostname.lower()
    return host in _COOKIE_HOST_SUFFIXES or any(host.endswith("." + s) for s in _COOKIE_HOST_SUFFIXES)


def _is_folder(item):
    return (item.get("dir") in (True, "1", "true") or item.get("file") is False
            or str(item.get("file_type")) == "0")


def _saved_fid(data):
    saved = data.get("save_as") or data
    ids = saved.get("save_as_top_fids") or saved.get("fid_list") or []
    return str(ids[0] if ids else saved.get("saved_fid") or "")


class QuarkProvider:
    provider_id = CloudProviderId.QUARK
    requires_auth = True

    def __init__(self):
        self._share_contexts = {}
        self._folders = {}
        self._folder_lock = asyncio.Lock()
        self._recovery_lock = asyncio.Lock()

    def parse_share_url(self, url: str) -> tuple[str, str]:
        parts, pwd = share_parts(url)
        match = re.fullmatch(r"/s/([\w-]+)/?", parts.path, re.ASCII)
        if not match or parts.hostname != "pan.quark.cn":
            return "", ""
        return match[1], pwd

    async def _api(self, credential, endpoint, *, query=None, payload=None):
        if not credential.cookie.strip():
            raise LoginExpiredError("请先登录夸克网盘并配置 Cookie")
        return await request_json(
            "夸克网盘", _API + endpoint,
            {**_HEADERS, "Origin": _HOME.rstrip("/"), "Cookie": credential.cookie},
            query={"pr": "ucpro", "fr": "pc", **(query or {})}, payload=payload, login=True,
        )

    async def check_login(self, credential: CloudCredential) -> LoginState:
        try:
            response = await self._api(credential, "member")
        except CloudError as exc:
            return LoginState(False, message=str(exc))
        data = response.get("data")
        if not isinstance(data, dict) or not data or data.get("is_login") is False:
            return LoginState(False, message="请重新登录夸克网盘")
        name = data.get("nickname") or data.get("name") or credential.account_name or "夸克网盘"
        return LoginState(True, name, "已登录")

    async def refresh_credential(self, credential: CloudCredential) -> CloudCredential:
        raise LoginExpiredError("请重新登录夸克网盘并更新 Cookie")

    async def resolve_share(self, url: str, credential: CloudCredential, *,
                            access_code: str = "", root_dir_id: str = "") -> ShareInfo:
        key, pwd = self.parse_share_url(url)
        if not key:
            raise ShareNotFoundError("无效的夸克网盘分享地址")
        pwd = access_code or pwd
        token = await self._api(credential, "share/sharepage/token",
                                payload={"pwd_id": key, "passcode": pwd})
        stoken = (token.get("data") or {}).get("stoken")
        if not stoken:
            raise ShareNotFoundError("夸克分享已失效，未获取到分享凭证")
        ctx = {"pwd_id": key, "stoken": stoken, "pdir_fid": root_dir_id or "0",
               "files": {}, "title": "", "account": credential.cookie}
        self._share_contexts[key] = ctx
        files = await self.list_share_files(key, credential)
        return ShareInfo(self.provider_id, key, key, pwd, ctx["title"] or key, files)

    async def list_share_files(self, share_id: str, credential: CloudCredential, *,
                               folder_id: str = "", share_code: str = "",
                               access_code: str = "") -> list[ShareFile]:
        ctx = self._share_contexts.get(share_id)
        if not ctx or ctx["account"] != credential.cookie:
            key = share_code or share_id
            return (await self.resolve_share(_HOME + "s/" + key, credential, access_code=access_code,
                                             root_dir_id=folder_id)).files
        parent = folder_id or ctx["pdir_fid"]
        files = []
        seen = set()
        for page in range(1, 1001):
            result = await self._api(credential, "share/sharepage/detail", query={
                "pwd_id": ctx["pwd_id"], "stoken": ctx["stoken"], "pdir_fid": parent,
                "_page": page, "_size": 100, "_fetch_total": 1, "_fetch_share": 1,
            })
            data = result.get("data") or {}
            ctx["title"] = (data.get("share") or {}).get("title") or ctx["title"]
            items = data.get("list")
            if not isinstance(items, list):
                raise DirectLinkError("夸克网盘未返回目录列表")
            previous = len(files)
            for item in items:
                fid = str(item["fid"])
                if fid in seen:
                    continue
                seen.add(fid)
                meta = ctx["files"].setdefault(fid, {"lock": asyncio.Lock()})
                meta.update(pdir_fid=parent, share_fid_token=item.get("share_fid_token"))
                files.append(ShareFile(fid, item["file_name"], int(item.get("size") or 0),
                                       _is_folder(item)))
            total = (result.get("metadata") or {}).get("_total", data.get("total"))
            if not items or (len(files) >= int(total) if total is not None else len(items) < 100):
                return files
            if previous == len(files):
                break
        raise DirectLinkError("夸克网盘目录分页异常，请选择子目录后重试")

    async def _temp_folder(self, credential):
        async with self._folder_lock:
            if credential.cookie in self._folders:
                return self._folders[credential.cookie]
            listing = await self._api(credential, "file/sort", query={
                "pdir_fid": "0", "_page": 1, "_size": 100, "_sort": "file_type:asc,file_name:asc",
            })
            items = (listing.get("data") or {}).get("list") or []
            folder = next((item["fid"] for item in items
                           if item.get("file_name") == _TEMP and _is_folder(item)), None)
            if not folder:
                result = await self._api(credential, "file", payload={
                    "pdir_fid": "0", "file_name": _TEMP, "dir_path": "", "dir_init_lock": False,
                })
                folder = (result.get("data") or {}).get("fid") or "0"
            self._folders[credential.cookie] = str(folder)
            return str(folder)

    async def _save(self, credential, ctx, file_id, meta):
        if not meta.get("share_fid_token"):
            raise DirectLinkError("夸克网盘缺少文件转存凭证，请重新解析分享")
        folder = await self._temp_folder(credential)
        result = await self._api(credential, "share/sharepage/save", payload={
            "fid_list": [file_id], "fid_token_list": [meta["share_fid_token"]],
            "to_pdir_fid": folder, "pdir_fid": meta["pdir_fid"], "pwd_id": ctx["pwd_id"],
            "stoken": ctx["stoken"], "scene": "link",
        })
        data = result.get("data") or {}
        if _saved_fid(data):
            return _saved_fid(data)
        task_id = data.get("task_id")
        if not task_id:
            raise DirectLinkError("夸克转存未返回任务编号，请检查网盘空间和分享权限")
        for retry in range(12):
            if retry:
                await asyncio.sleep(1)
            task = await self._api(credential, "task", query={"task_id": task_id, "retry_index": retry})
            data = task.get("data") or {}
            status = str(data.get("status", ""))
            if status in ("2", "success", "finished") or (not status and _saved_fid(data)):
                if _saved_fid(data):
                    return _saved_fid(data)
                raise DirectLinkError("夸克转存完成但未返回文件编号，请检查网盘")
            if status not in ("", "0", "1", "running", "pending"):
                raise DirectLinkError("夸克转存失败，请检查网盘空间和分享权限")
        raise DirectLinkError("夸克转存超时，请稍后检查网盘后重试")

    async def fetch_direct_link(self, file_id: str, share_id: str, credential: CloudCredential, *,
                                share_url: str = "", access_code: str = "") -> DirectLink:
        async with self._recovery_lock:
            ctx = self._share_contexts.get(share_id)
            if not ctx or ctx["account"] != credential.cookie or file_id not in ctx["files"]:
                key = await recover_file(self, credential, share_url or _HOME + "s/" + share_id,
                                         access_code, file_id)
                ctx = self._share_contexts[key]
        meta = ctx["files"][file_id]
        async with meta["lock"]:
            if not meta.get("saved_fid"):
                meta["saved_fid"] = await self._save(credential, ctx, file_id, meta)
        response = await self._api(credential, "file/download", payload={"fids": [meta["saved_fid"]]})
        data = response.get("data") or {}
        item = data[0] if isinstance(data, list) else data
        dl_url = download_url(item.get("download_url"))
        trusted = _is_quark_cookie_url(dl_url)
        return DirectLink(
            dl_url,
            headers=_HEADERS.copy() if trusted else {},
            cookie=credential.cookie if trusted else "",
        )

    async def refresh_direct_link(self, file_id: str, share_id: str, credential: CloudCredential, *,
                                  share_url: str = "", access_code: str = "") -> DirectLink:
        return await self.fetch_direct_link(file_id, share_id, credential, share_url=share_url,
                                            access_code=access_code)
