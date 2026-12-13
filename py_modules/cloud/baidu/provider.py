"""百度网盘 —— OpenAPI CloudProvider 实现。"""

from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from cloud.errors import (
    DirectLinkError,
    LoginExpiredError,
    ShareAccessDeniedError,
    ShareNotFoundError,
)
from cloud.models import (
    CloudProviderId, CloudCredential, ShareInfo, DirectLink, LoginState, ShareFile,
)

from .openapi import (
    BaiduOpenApiError,
    build_baidu_oauth_authorize_url,
    exchange_baidu_oauth_code,
    refresh_baidu_oauth_token,
    fetch_baidu_openapi_user_info,
    resolve_baidu_openapi_share_url as _openapi_resolve_share,
    fetch_baidu_openapi_download_url as _openapi_fetch_download_url,
    is_baidu_openapi_auth_error,
    FREEDECK_BAIDU_APP_KEY,
    FREEDECK_BAIDU_SECRET_KEY,
)
from .client import (
    BaiduApiError,
    fetch_baidu_download_url as _web_fetch_download_url,
    is_baidu_web_auth_error,
    resolve_baidu_share as _web_resolve_share,
)


def _with_access_code(url: str, access_code: str) -> str:
    url = str(url or "").strip()
    code = str(access_code or "").strip()
    if not url or not code:
        return url
    try:
        parsed = urlsplit(url)
    except ValueError:
        return url
    params = parse_qsl(parsed.query or "", keep_blank_values=True)
    if any(k.lower() in ("pwd", "password") and str(v or "").strip() for k, v in params):
        return url
    filtered = [(k, v) for k, v in params if k.lower() not in ("pwd", "password") or str(v or "").strip()]
    filtered.append(("pwd", code))
    new_query = urlencode(filtered)
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, new_query, parsed.fragment))


def _map_baidu_error(exc: Exception, *, default_exc=DirectLinkError) -> Exception:
    msg = str(exc or "").strip()
    lower = msg.lower()
    if is_baidu_openapi_auth_error(exc) or is_baidu_web_auth_error(exc) or any(
        tok in lower for tok in ("未授权", "登录已过期", "access token", "bduss")
    ):
        return LoginExpiredError(msg or "百度网盘登录已过期")
    if any(tok in lower for tok in ("提取码", "errno=-9", "errno=-62", "9019")):
        return ShareAccessDeniedError(msg or "百度网盘提取码错误")
    if any(tok in lower for tok in ("分享已过期", "已失效", "不存在", "已取消", "shareexpired", "errno=-7", "errno=105")):
        return ShareNotFoundError(msg or "百度网盘分享不存在或已失效")
    return default_exc(msg or "百度网盘请求失败")


def _normalize_share_files(raw_files) -> list[ShareFile]:
    files: list[ShareFile] = []
    for f in raw_files or ():
        name = str(getattr(f, "name", "") or "").strip()
        file_id = str(getattr(f, "file_id", "") or "").strip()
        if not name:
            continue
        files.append(
            ShareFile(
                file_id=file_id,
                name=name,
                size_bytes=max(0, int(getattr(f, "size_bytes", getattr(f, "size", 0)) or 0)),
                is_directory=bool(getattr(f, "is_directory", getattr(f, "is_folder", False))),
                path=str(getattr(f, "path", "") or ""),
            )
        )
    return files


class BaiduOpenApiProvider:
    """百度网盘 OpenAPI CloudProvider."""

    def __init__(self) -> None:
        self._share_contexts: dict[str, dict] = {}
        self._share_urls: dict[str, str] = {}

    @property
    def provider_id(self) -> CloudProviderId:
        return CloudProviderId.BAIDU

    # ── 登录 ──────────────────────────────

    async def check_login(self, credential: CloudCredential) -> LoginState:
        if not credential.access_token and not credential.cookie:
            return LoginState(logged_in=False, account_name="", message="未授权")
        if not credential.access_token and credential.cookie:
            return LoginState(logged_in=True, account_name=credential.account_name or "百度网盘", message="Cookie 已配置")
        try:
            info = await fetch_baidu_openapi_user_info(access_token=credential.access_token)
            return LoginState(
                logged_in=True,
                account_name=str(info.get("baidu_name", "") or info.get("netdisk_name", "")),
                message="已授权",
            )
        except Exception as e:
            return LoginState(logged_in=False, account_name="", message=str(e))

    async def refresh_credential(self, credential: CloudCredential) -> CloudCredential:
        token_data = await refresh_baidu_oauth_token(
            app_key=credential.raw_extra.get("app_key", FREEDECK_BAIDU_APP_KEY) or FREEDECK_BAIDU_APP_KEY,
            secret_key=credential.raw_extra.get("secret_key", FREEDECK_BAIDU_SECRET_KEY) or FREEDECK_BAIDU_SECRET_KEY,
            refresh_token=credential.refresh_token,
        )
        credential.access_token = token_data.get("access_token", "")
        credential.refresh_token = token_data.get("refresh_token", credential.refresh_token)
        return credential

    # ── 分享 ──────────────────────────────

    def parse_share_url(self, url: str) -> tuple[str, str]:
        parsed = urlsplit(str(url or ""))
        surl = ""
        if (parsed.hostname or "").lower() in {"pan.baidu.com", "yun.baidu.com"}:
            path = parsed.path or ""
            surl = path.split("/s/1")[-1] if "/s/1" in path else path.strip("/")
        params = {k.lower(): v for k, v in parse_qsl(parsed.query or "")}
        pwd = params.get("pwd") or params.get("password") or ""
        return surl, pwd

    async def resolve_share(self, url: str, credential: CloudCredential, *,
                            access_code: str = "", root_dir_id: str = "") -> ShareInfo:
        target_url = _with_access_code(url, access_code)
        try:
            raw_share, ctx = await _openapi_resolve_share(share_url=target_url)
            share_id = str(ctx.get("share_id", "") or getattr(raw_share, "share_id", "")).strip()
            self._share_contexts[share_id] = ctx
            self._share_urls[share_id] = target_url
            return ShareInfo(
                provider=CloudProviderId.BAIDU,
                share_code=str(getattr(raw_share, "share_code", "") or ctx.get("surl", "")),
                share_id=share_id,
                access_code=str(ctx.get("pwd", "") or access_code or ""),
                title=str(getattr(raw_share, "title", "") or ""),
                files=_normalize_share_files(getattr(raw_share, "files", ())),
            )
        except Exception as openapi_exc:
            if not credential or not credential.cookie:
                raise _map_baidu_error(openapi_exc, default_exc=ShareNotFoundError) from openapi_exc

        try:
            raw_share, ctx = await _web_resolve_share(target_url, credential.cookie or "")
        except Exception as web_exc:
            raise _map_baidu_error(web_exc, default_exc=ShareNotFoundError) from web_exc
        share_id = str(ctx.get("share_id", "") or getattr(raw_share, "share_id", "")).strip()
        norm_files = _normalize_share_files(getattr(raw_share, "files", ()))
        ctx.setdefault("share_source", "public_share_url")
        ctx.setdefault("share_id", share_id)
        ctx.setdefault("share_url", target_url)
        ctx.setdefault("pwd", str(ctx.get("pwd", "") or access_code or getattr(raw_share, "access_code", "") or ""))
        ctx_files = ctx.get("files") if isinstance(ctx.get("files"), dict) else {}
        for f in norm_files:
            if f.file_id and f.file_id not in ctx_files:
                ctx_files[f.file_id] = {
                    "name": f.name,
                    "size": f.size_bytes,
                    "path": f.path,
                    "is_folder": f.is_directory,
                }
        ctx["files"] = ctx_files
        self._share_contexts[share_id] = ctx
        self._share_urls[share_id] = target_url
        return ShareInfo(
            provider=CloudProviderId.BAIDU,
            share_code=str(getattr(raw_share, "share_code", "") or ctx.get("surl", "")),
            share_id=share_id,
            access_code=str(ctx.get("pwd", "") or access_code or ""),
            title=str(getattr(raw_share, "title", "") or ""),
            files=norm_files,
        )

    async def fetch_direct_link(
        self,
        file_id: str,
        share_id: str,
        credential: CloudCredential,
        *,
        share_url: str = "",
        access_code: str = "",
        force_refresh: bool = False,
    ) -> DirectLink:
        ctx = self._share_contexts.get(str(share_id or "").strip())
        resolved_url = str(share_url or self._share_urls.get(str(share_id or "").strip(), "") or "").strip()
        if ctx is None and resolved_url:
            info = await self.resolve_share(resolved_url, credential, access_code=access_code)
            ctx = self._share_contexts.get(info.share_id) or self._share_contexts.get(str(share_id or "").strip())
        if ctx is None:
            ctx = {"share_id": str(share_id or "").strip()}
        if force_refresh and isinstance(ctx.get("files"), dict):
            meta = ctx["files"].get(str(file_id or "").strip())
            if isinstance(meta, dict):
                meta.pop("dlink", None)

        try:
            if credential.access_token:
                dlink = await _openapi_fetch_download_url(
                    access_token=credential.access_token,
                    share_ctx=ctx,
                    file_id=file_id,
                    web_cookie=credential.cookie or "",
                    force_refresh=force_refresh,
                )
                return DirectLink(
                    url=dlink,
                    expires_at=0.0,
                    headers={"User-Agent": "pan.baidu.com", "Referer": "https://pan.baidu.com/"},
                )
            dlink = await _web_fetch_download_url(credential.cookie or "", ctx, file_id)
            return DirectLink(
                url=dlink,
                expires_at=0.0,
                cookie=credential.cookie or "",
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Referer": "https://pan.baidu.com/"},
            )
        except Exception as exc:
            raise _map_baidu_error(exc, default_exc=DirectLinkError) from exc

    async def refresh_direct_link(
        self,
        file_id: str,
        share_id: str,
        credential: CloudCredential,
        *,
        share_url: str = "",
        access_code: str = "",
    ) -> DirectLink:
        return await self.fetch_direct_link(
            file_id,
            share_id,
            credential,
            share_url=share_url,
            access_code=access_code,
            force_refresh=True,
        )
