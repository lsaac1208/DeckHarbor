"""城通网盘公开文件及目录分享。"""

from __future__ import annotations

import re

from .._utils import pick_first
from ..direct.provider import download_url, recover_file, request_json, share_parts
from ..errors import DirectLinkError, DirectLinkExpiredError, ShareNotFoundError
from ..models import CloudCredential, CloudProviderId, DirectLink, LoginState, ShareFile, ShareInfo

_API = "https://webapi.ctfile.com/"
_HOME = "https://www.ctfile.com/"


def _size(value):
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kmgtp]?)(?:i?b)?",
                         str(value or 0).replace(",", "").strip().lower())
    if not match:
        return 0
    return int(float(match[1]) * 1024 ** " kmgtp".index(match[2]))


def _enabled(value):
    return str(value).lower() in ("1", "true", "yes")


def _parse(url):
    parts, pwd = share_parts(url, ("p", "passcode"))
    host = parts.hostname or ""
    valid = any(host == domain or host.endswith("." + domain)
                for domain in ("ctfile.com", "ctfile.net", "t00y.com"))
    match = re.fullmatch(r"/([fd])/([\w-]+)/?", parts.path, re.ASCII)
    if not valid or not match:
        return "", "", ""
    return match[1], match[2], pwd


def _metadata(response, item, public_id):
    return {
        "public_id": public_id,
        "userid": item.get("userid") or pick_first(response, "userid", "uid"),
        "file_id": item.get("file_id") or public_id,
        "file_chk": item.get("file_chk") or pick_first(response, "file_chk"),
        "is_vip": _enabled(item.get("is_vip", pick_first(response, "is_vip"))),
        **{k: v for obj in (response, response.get("data") or {}, item) for k, v in obj.items()
           if k.startswith("vip_") and k.endswith("_url")},
    }


class CtfileProvider:
    provider_id = CloudProviderId.CTFILE
    requires_auth = False

    def __init__(self):
        self._share_contexts = {}

    def parse_share_url(self, url: str) -> tuple[str, str]:
        _, key, pwd = _parse(url)
        return key, pwd

    async def check_login(self, credential: CloudCredential) -> LoginState:
        return LoginState(True, "城通网盘公开分享", "支持公开文件与目录解析")

    async def refresh_credential(self, credential: CloudCredential) -> CloudCredential:
        return credential

    async def _api(self, credential, endpoint, **query):
        headers = {"Referer": _HOME}
        if credential.cookie:
            headers["Cookie"] = credential.cookie
        return await request_json("城通网盘", _API + endpoint, headers, query=query)

    async def _file(self, public_id, pwd, credential):
        result = await self._api(credential, "getfile.php", path="f", f=public_id,
                                 passcode=pwd, token=0, ref=_HOME)
        item = pick_first(result, "file") or result.get("data") or result
        if not isinstance(item, dict) or not (item.get("file_id") or item.get("file_name")):
            raise ShareNotFoundError("城通网盘文件已失效或不存在")
        return item, _metadata(result, item, public_id)

    async def resolve_share(self, url: str, credential: CloudCredential, *,
                            access_code: str = "", root_dir_id: str = "") -> ShareInfo:
        kind, key, pwd = _parse(url)
        if not key:
            raise ShareNotFoundError("无效的城通网盘分享地址")
        pwd = access_code or pwd
        ctx = {"password": pwd, "files": {}, "title": key, "kind": kind}
        self._share_contexts[key] = ctx
        if kind == "d":
            files = await self.list_share_files(key, credential, folder_id=root_dir_id)
        else:
            item, meta = await self._file(key, pwd, credential)
            fid = str(meta["file_id"])
            ctx["files"][fid] = meta
            ctx["title"] = item.get("file_name") or key
            files = [ShareFile(fid, ctx["title"], _size(pick_first(item, "file_size", "size")), False)]
        return ShareInfo(self.provider_id, key, key, pwd, ctx["title"], files)

    async def list_share_files(self, share_id: str, credential: CloudCredential, *,
                               folder_id: str = "", share_code: str = "",
                               access_code: str = "") -> list[ShareFile]:
        ctx = self._share_contexts.setdefault(share_id, {
            "password": access_code, "files": {}, "kind": "d", "title": share_id,
        })
        if ctx["kind"] == "f":
            info = await self.resolve_share(_HOME + "f/" + share_id, credential,
                                            access_code=access_code or ctx["password"])
            return info.files
        result = await self._api(credential, "getdir.php", path="d", d=share_code or share_id,
                                 folder_id=folder_id, passcode=access_code or ctx["password"],
                                 token=0, ref=_HOME)
        items = pick_first(result, "aaData")
        if not isinstance(items, list):
            raise DirectLinkError("城通网盘未返回目录列表，请检查分享和提取码")
        ctx["title"] = pick_first(result, "folder_name", "dir_name") or ctx["title"]
        files = []
        for item in items:
            if not isinstance(item, dict):
                raise DirectLinkError("城通网盘目录格式不受支持")
            directory = (_enabled(pick_first(item, "is_dir", "is_folder", "is_directory"))
                         or str(pick_first(item, "file_type", "type")).lower() in ("folder", "dir", "d")
                         or (item.get("folder_id") and not item.get("file_id")))
            fid = item.get("folder_id") if directory else None
            fid = str(fid or item.get("file_id") or item.get("id") or "")
            name = pick_first(item, "file_name", "folder_name", "name")
            if not fid or not name:
                raise DirectLinkError("城通网盘目录缺少文件编号或名称")
            files.append(ShareFile(fid, name, _size(pick_first(item, "file_size", "size")),
                                   bool(directory)))
            if not directory:
                public_id = item.get("file_code") or item.get("file_key") or fid
                ctx["files"][fid] = _metadata(result, item, public_id)
        return files

    async def _link(self, file_id, share_id, credential, share_url, access_code, refresh):
        kind, key, pwd = _parse(share_url)
        ctx = self._share_contexts.get(share_id, {})
        meta = ctx.get("files", {}).get(file_id, {})
        if not meta and kind == "d":
            recovered_id = await recover_file(
                self, credential, share_url or (_HOME + "d/" + share_id),
                access_code or ctx.get("password") or pwd, file_id,
            )
            ctx = self._share_contexts.get(recovered_id or share_id, {})
            meta = ctx.get("files", {}).get(file_id, {})
        vip_url = meta.get("vip_dx_url") if meta.get("is_vip") else None
        if refresh or not (vip_url or (meta.get("file_chk") and meta.get("userid"))):
            public_id = meta.get("public_id") or (key if kind == "f" else file_id)
            password = access_code or ctx.get("password") or pwd
            _, meta = await self._file(public_id, password, credential)
            if ctx:
                ctx["files"][file_id] = meta
            vip_url = meta.get("vip_dx_url") if meta.get("is_vip") else None
        url = vip_url
        if not url:
            if not meta.get("file_chk") or not meta.get("userid"):
                raise DirectLinkExpiredError("城通网盘文件校验信息已失效，请重新解析分享")
            result = await self._api(credential, "get_file_url.php", uid=meta["userid"],
                                     fid=meta["file_id"], file_chk=meta["file_chk"], app=0, acheck=2)
            url = pick_first(result, "downurl", "url", "download_url", "file_url")
        return DirectLink(download_url(url), headers={"Referer": _HOME})

    async def fetch_direct_link(self, file_id: str, share_id: str, credential: CloudCredential, *,
                                share_url: str = "", access_code: str = "") -> DirectLink:
        return await self._link(file_id, share_id, credential, share_url, access_code, False)

    async def refresh_direct_link(self, file_id: str, share_id: str, credential: CloudCredential, *,
                                  share_url: str = "", access_code: str = "") -> DirectLink:
        return await self._link(file_id, share_id, credential, share_url, access_code, True)
