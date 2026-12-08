"""天翼云盘 —— HTTP 路由模块。

为本地 aiohttp 服务提供登录桥接 API:
  - GET  /login_bridge.html         登录桥接页面
  - POST /api/tianyi/login/check    快速检查登录态
  - POST /api/tianyi/login/qr/start 启动二维码会话
  - GET  /api/tianyi/login/qr/status 轮询二维码状态
  - POST /api/tianyi/login/qr/stop  停止二维码会话
  - GET  /api/tianyi/login/qr/image 返回二维码图片
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import ipaddress
import logging
import os
import re
import secrets
import socket
import tempfile
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

import aiohttp
from aiohttp import web
from yarl import URL

from cloud._utils import steamos_ssl_context
from cover_resolver import CoverResolver, find_steam_grid_file, rewrite_legacy_cover_urls

_LOGGER = logging.getLogger("NewFreedeck")
_COVER_MAX_BYTES = 5 * 1024 * 1024
_COVER_DISK_MAX_BYTES = 300 * 1024 * 1024
_COVER_FAILURE_TTL = 60
_STEAM_GRID_APPID = re.compile(r"^[1-9][0-9]{0,9}$")
_COVER_HOSTS = {
    "panyiwei.xyz", "thumbnails.libretro.com", "shared.akamai.steamstatic.com",
    "cdn.akamai.steamstatic.com", "steamcdn-a.akamaihd.net", "shared.fastly.steamstatic.com",
    "dl.flathub.org", "cdn2.steamgriddb.com", "images.igdb.com", "raw.githubusercontent.com",
    "cloud.189.cn",
    "switch.cdn.fortheusers.org", "cdn.jsdelivr.net", "shared.st.dl.eccdnx.com",
    "media.st.dl.eccdnx.com", "img-eshop.cdn.nintendo.net", "cdn.cloudflare.steamstatic.com",
}
_COVER_SUFFIXES = (
    ".steamstatic.com", ".steamusercontent.com", ".akamaihd.net", ".libretro.com",
    ".flathub.org", ".steamgriddb.com", ".igdb.com", ".panyiwei.xyz",
    ".fortheusers.org", ".jsdelivr.net", ".eccdnx.com", ".nintendo.net", ".nintendo.com",
    ".githubusercontent.com",
)


@web.middleware
async def _loopback_host(request, handler):
    hosts = request.headers.getall("Host", ())
    if len(hosts) != 1 or hosts[0].lower() not in {"127.0.0.1:20065", "localhost:20065"}:
        raise web.HTTPBadRequest(text="Invalid Host header")
    return await handler(request)


def _validate_cover_url(raw: str) -> URL:
    url = URL(raw)
    host = url.raw_host
    if (
        url.scheme not in {"http", "https"} or not host or url.user is not None
        or url.password is not None or url.port != (443 if url.scheme == "https" else 80)
        or (host not in _COVER_HOSTS and not host.endswith(_COVER_SUFFIXES))
    ):
        raise ValueError("untrusted cover URL")
    return url.with_fragment(None)


_STEAM302_PROXY_HOSTS = {
    "shared.akamai.steamstatic.com",
    "cdn.akamai.steamstatic.com",
    "steamcdn-a.akamaihd.net",
    "shared.fastly.steamstatic.com",
    "raw.githubusercontent.com",
    "api.github.com",
    "store.steampowered.com",
    "www.steamgriddb.com",
    "cdn2.steamgriddb.com",
    "shared.st.dl.eccdnx.com",
    "media.st.dl.eccdnx.com",
    "cdn.cloudflare.steamstatic.com",
}
_STEAM302_PROXY_SUFFIXES = (
    ".steamstatic.com",
    ".steamusercontent.com",
    ".akamaihd.net",
)


def _public_ip(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not (ip.is_private or ip.is_reserved or ip.is_multicast)


def _allow_loopback_proxy(host: str, port: int, address: str) -> bool:
    """Allow SteamCommunity 302 local loopback proxy for allowlisted Steam/GitHub hosts on 80/443."""
    if port not in (80, 443):
        return False
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if not ip.is_loopback:
        return False
    normalized = host.lower().rstrip(".")
    return normalized in _STEAM302_PROXY_HOSTS or normalized.endswith(_STEAM302_PROXY_SUFFIXES)


class _CoverResolver(aiohttp.abc.AbstractResolver):
    """Validate DNS results before the connector uses those same addresses."""

    def __init__(self):
        self._resolver = aiohttp.DefaultResolver()

    async def resolve(self, host, port=0, family=socket.AF_INET):
        addresses = await self._resolver.resolve(host, port, family)
        if not addresses or any(
            not _public_ip(item["host"]) and not _allow_loopback_proxy(host, port, item["host"])
            for item in addresses
        ):
            raise OSError("cover host resolved to a non-public address")
        return addresses

    async def close(self):
        await self._resolver.close()


def _read_grid_image(path: Path) -> tuple[bytes, str] | None:
    try:
        if not path.is_file():
            return None
        if path.is_symlink():
            path.resolve().relative_to(path.parent.resolve())
        with path.open("rb") as handle:
            data = handle.read(_COVER_MAX_BYTES + 1)
    except (OSError, ValueError):
        return None
    mime = _image_mime(data)
    if len(data) > _COVER_MAX_BYTES or mime is None:
        return None
    return data, mime


def _image_mime(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 16 and data[:4] == b"RIFF" and data[8:16] in (b"WEBPVP8 ", b"WEBPVP8L", b"WEBPVP8X"):
        return "image/webp"
    if len(data) >= 16 and data[4:8] == b"ftyp":
        box_size = int.from_bytes(data[:4], "big")
        if 16 <= box_size <= len(data) and box_size % 4 == 0:
            avif_brands = (b"avif", b"avis")
            if data[8:12] in avif_brands or any(data[i:i + 4] in avif_brands for i in range(16, box_size, 4)):
                return "image/avif"
    return None


def _read_cover_disk(path: Path) -> tuple[bytes, str] | None:
    try:
        with path.open("rb") as file:
            data = file.read(_COVER_MAX_BYTES + 1)
        mime = _image_mime(data)
        if len(data) > _COVER_MAX_BYTES or mime is None:
            path.unlink(missing_ok=True)
            return None
        return data, mime
    except OSError:
        return None


def _prune_cover_disk(root: Path) -> None:
    files = []
    total = 0
    for path in root.glob("*/*"):
        if not re.fullmatch(r"[a-f0-9]{32}", path.name) or path.is_symlink():
            continue
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        files.append((stat.st_mtime_ns, stat.st_size, path))
        total += stat.st_size
    if total > _COVER_DISK_MAX_BYTES:
        for _, size, path in sorted(files):
            path.unlink(missing_ok=True)
            total -= size
            if total <= _COVER_DISK_MAX_BYTES:
                break


def _write_cover_disk(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".cover-")
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class BaiduOAuthState:
    def __init__(self):
        self._pending: OrderedDict[str, float] = OrderedDict()

    def issue(self) -> str:
        state = secrets.token_urlsafe(32)
        self._pending[state] = time.monotonic() + 600
        if len(self._pending) > 32:
            self._pending.popitem(last=False)
        return state

    def consume(self, state: str) -> bool:
        return self._pending.pop(state, 0) > time.monotonic()


# ── 封面缓存 ─────────────────────────────

class CoverCache:
    """LRU 内存缓存：存储封面图片字节 + content-type。"""

    def __init__(self, max_items: int = 300, max_bytes: int = 80 * 1024 * 1024):
        self._store: OrderedDict[str, tuple[bytes, str]] = OrderedDict()
        self._max_items = max_items
        self._max_bytes = max_bytes
        self._cur_bytes = 0

    def get(self, key: str) -> tuple[bytes, str] | None:
        entry = self._store.get(key)
        if entry is None:
            return None
        self._store.move_to_end(key)
        return entry

    def set(self, key: str, data: bytes, content_type: str):
        old = self._store.pop(key, None)
        if old is not None:
            self._cur_bytes -= len(old[0])
        size = len(data)
        if size > self._max_bytes or self._max_items <= 0:
            return
        while len(self._store) >= self._max_items or self._cur_bytes + size > self._max_bytes:
            _, (old_data, _) = self._store.popitem(last=False)
            self._cur_bytes -= len(old_data)
        self._store[key] = (data, content_type)
        self._cur_bytes += size

    def stats(self) -> dict:
        return {"items": len(self._store), "bytes": self._cur_bytes}

def _login_bridge_dir() -> Path:
    """返回 login_bridge.html 所在目录，优先用 Decky 注入的插件目录。"""
    try:
        import decky
        return Path(decky.DECKY_PLUGIN_DIR) / "defaults" / "tianyi_library_ui"
    except Exception:
        return Path(__file__).resolve().parents[2] / "defaults" / "tianyi_library_ui"

def _emulator_icons_dir() -> Path:
    """返回模拟器图标所在目录。"""
    try:
        import decky
        return Path(decky.DECKY_PLUGIN_DIR) / "dist" / "emulator_icons"
    except Exception:
        return Path(__file__).resolve().parents[2] / "dist" / "emulator_icons"


class TianyiHttpRoutes:
    """天翼 HTTP 路由处理器。

    绑定到 aiohttp Application 上。
    """

    def __init__(self, qr_login_manager: Any, *, store=None, oauth_state=None, sgdb_key_getter=None):
        self._qr = qr_login_manager
        self._store = store if store is not None else getattr(qr_login_manager, "_store", None)
        self._oauth_state = oauth_state if oauth_state is not None else BaiduOAuthState()
        self._sgdb_key_getter = sgdb_key_getter
        self._game_cover_resolver: CoverResolver | None = None
        self._cover_session: aiohttp.ClientSession | None = None
        self._cover_resolver: _CoverResolver | None = None
        self._cover_cache = CoverCache()
        self._cover_disk_dir: Path | None = None
        self._cover_disk_lock = asyncio.Lock()
        self._cover_disk_pruned = False
        self._cover_inflight: dict[str, asyncio.Task] = {}
        self._cover_negative: OrderedDict[str, float] = OrderedDict()
        self._cover_host_failures: OrderedDict[str, tuple[int, float]] = OrderedDict()
        self._closed = False

    @staticmethod
    def _cover_disk_key(url: str) -> str:
        return hashlib.sha256(url.encode()).hexdigest()[:32]

    def _cover_disk_path(self, url: str) -> Path:
        if self._cover_disk_dir is None:
            home = os.environ.get("DECKY_USER_HOME", os.path.expanduser("~"))
            self._cover_disk_dir = Path(home) / ".local" / "share" / "NewFreedeck" / "cache" / "covers"
        key = self._cover_disk_key(url)
        return self._cover_disk_dir / key[:2] / key

    async def _ensure_cover_session(self):
        if self._cover_session is None:
            self._cover_resolver = _CoverResolver()
            connector = aiohttp.TCPConnector(
                resolver=self._cover_resolver,
                ssl=steamos_ssl_context(),
                limit=20,
                limit_per_host=8,
                ttl_dns_cache=300,
            )
            self._cover_session = aiohttp.ClientSession(
                connector=connector, timeout=aiohttp.ClientTimeout(total=8, connect=4),
                cookie_jar=aiohttp.DummyCookieJar(),
            )

    async def close(self):
        self._closed = True
        tasks = list(self._cover_inflight.values())
        for task in tasks:
            task.cancel()
        if self._cover_session is not None:
            await self._cover_session.close()
        if self._cover_resolver is not None:
            await self._cover_resolver.close()
        if tasks:
            await asyncio.wait(tasks, timeout=0.5)

    def setup(self, app: web.Application) -> None:
        """注册所有路由到 aiohttp app。"""
        app.middlewares.append(_loopback_host)
        app.router.add_get("/login_bridge.html", self._handle_login_bridge)
        app.router.add_get("/login_bridge.js", self._handle_login_bridge_js)
        app.router.add_post("/api/tianyi/login/check", self._handle_login_check)
        app.router.add_post("/api/tianyi/login/qr/start", self._handle_qr_start)
        app.router.add_get("/api/tianyi/login/qr/status", self._handle_qr_status)
        app.router.add_post("/api/tianyi/login/qr/stop", self._handle_qr_stop)
        app.router.add_get("/api/tianyi/login/qr/image", self._handle_qr_image)
        app.router.add_get("/proxy/cover", self._handle_cover_proxy)
        app.router.add_get("/proxy/steam_grid/{appid}", self._handle_steam_grid)
        app.router.add_get("/emulator_icons/{name}", self._handle_emulator_icon)
        app.router.add_get("/baidu/oauth/callback", self._handle_baidu_oauth_callback)
        _LOGGER.info("Tianyi HTTP routes registered")

    # ── 静态页面 ──────────────────────────

    async def _handle_login_bridge(self, _request: web.Request) -> web.Response:
        path = _login_bridge_dir() / "login_bridge.html"
        if not path.exists():
            return web.Response(text="login_bridge.html not found", status=404)
        return web.FileResponse(path)

    async def _handle_login_bridge_js(self, _request: web.Request) -> web.Response:
        path = _login_bridge_dir() / "login_bridge.js"
        if not path.exists():
            return web.Response(text="login_bridge.js not found", status=404)
        return web.FileResponse(path)

    # ── 模拟器图标 ──────────────────────────

    async def _handle_emulator_icon(self, request: web.Request) -> web.Response:
        """返回模拟器图标文件（webp/svg/png）。"""
        name = request.match_info.get("name", "")
        if not name or "/" in name or ".." in name:
            return web.Response(text="bad name", status=400)
        path = _emulator_icons_dir() / name
        if not path.exists():
            return web.Response(text="not found", status=404)
        return web.FileResponse(path)

    # ── 百度网盘 OAuth 回调 ────────────────

    async def _handle_baidu_oauth_callback(self, request: web.Request) -> web.Response:
        """百度 OAuth 回调页面 — 接收 code 并自动完成授权。"""
        code = request.query.get("code", "")
        error = request.query.get("error", "")
        error_desc = request.query.get("error_description", "")
        if not self._oauth_state.consume(request.query.get("state", "")):
            return web.Response(text="OAuth state 无效或已过期，请重新授权", status=400)
        if error:
            return web.Response(
                text=f"<html><body style='font-family:sans-serif;text-align:center;padding-top:60px;'>"
                     f"<h3 style='color:red;'>授权失败</h3><p>{html.escape(error_desc or error)}</p></body></html>",
                content_type="text/html", status=200,
            )
        if not code:
            return web.Response(
                text="<html><body style='font-family:sans-serif;text-align:center;padding-top:60px;'>"
                     "<h3>缺少授权码</h3><p>请返回重试</p></body></html>",
                content_type="text/html", status=400,
            )

        # 自动用 code 换 token
        success = False
        error_msg = ""
        try:
            from cloud.baidu.openapi import (
                exchange_baidu_oauth_code,
                FREEDECK_BAIDU_APP_KEY,
                FREEDECK_BAIDU_SECRET_KEY,
                FREEDECK_BAIDU_REDIRECT_URI,
            )
            token_data = await exchange_baidu_oauth_code(
                app_key=FREEDECK_BAIDU_APP_KEY,
                secret_key=FREEDECK_BAIDU_SECRET_KEY,
                code=code,
                redirect_uri=FREEDECK_BAIDU_REDIRECT_URI,
            )
            if token_data.get("access_token"):
                # 保存到 credentials.json
                from cloud.models import CloudCredential, CloudProviderId
                if self._store is None:
                    raise RuntimeError("凭证存储未初始化")
                cred = CloudCredential(
                    provider=CloudProviderId.BAIDU,
                    cookie="",
                    access_token=token_data.get("access_token", ""),
                    refresh_token=token_data.get("refresh_token", ""),
                    account_name="",
                    raw_extra={"app_key": FREEDECK_BAIDU_APP_KEY, "secret_key": FREEDECK_BAIDU_SECRET_KEY},
                )
                self._store.save(cred)
                success = True
        except Exception as e:
            error_msg = str(e)

        if success:
            page = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>授权成功</title>
<style>body{font-family:sans-serif;text-align:center;padding-top:80px;background:#1a1a2e;color:#eee;}
.success{color:#4ecca3;font-size:48px;margin-bottom:16px;}p{color:#999;}</style></head>
<body><div class="success">&#10004;</div><h2>授权成功</h2><p>可以关闭此页面</p></body></html>"""
        else:
            page = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>授权失败</title>
<style>body{{font-family:sans-serif;text-align:center;padding-top:80px;background:#1a1a2e;color:#eee;}}
.fail{{color:#e74c4c;font-size:48px;margin-bottom:16px;}}p{{color:#999;}}</style></head>
<body><div class="fail">&#10008;</div><h2>授权失败</h2><p>{html.escape(error_msg or '未知错误')}</p></body></html>"""
        return web.Response(text=page, content_type="text/html")

    # ── 封面代理 ──────────────────────────

    def _game_cover_engine(self) -> CoverResolver:
        if self._game_cover_resolver is None:
            home = Path(os.environ.get("DECKY_USER_HOME", os.path.expanduser("~")))
            self._game_cover_resolver = CoverResolver(
                home / ".local" / "share" / "NewFreedeck",
                sgdb_key_getter=self._sgdb_key_getter,
                home=home,
            )
        return self._game_cover_resolver

    async def _handle_steam_grid(self, request: web.Request) -> web.Response:
        appid = str(request.match_info.get("appid", ""))
        if not _STEAM_GRID_APPID.fullmatch(appid):
            return web.Response(text="bad appid", status=400)
        path = find_steam_grid_file(appid)
        if path is None:
            return web.Response(text="not found", status=404)
        cached = _read_grid_image(path)
        if cached is None:
            return web.Response(text="not found", status=404)
        body, mime = cached
        return web.Response(body=body, content_type=mime, headers={"Cache-Control": "public, max-age=3600"})

    async def _handle_cover_proxy(self, request: web.Request) -> web.Response:
        raw_url = str(request.query.get("url") or "").strip()
        title = str(request.query.get("title") or "").strip()
        title_en = str(request.query.get("title_en") or "").strip()
        platform = str(request.query.get("platform") or "").strip()
        appid = str(request.query.get("appid") or "").strip()

        validated = None
        if raw_url:
            try:
                validated = _validate_cover_url(raw_url)
            except ValueError:
                return web.Response(text="bad url", status=400)
        elif not title and not title_en and not appid:
            return web.Response(text="bad url", status=400)

        if self._closed:
            return web.Response(text="cover proxy stopped", status=503)

        if _STEAM_GRID_APPID.fullmatch(appid):
            found = find_steam_grid_file(appid)
            grid = _read_grid_image(found) if found is not None else None
            if grid is not None:
                body, mime = grid
                return web.Response(body=body, content_type=mime, headers={"Cache-Control": "public, max-age=3600"})

        if validated is not None and not title and not title_en:
            return await self._serve_direct_cover(validated)
        if validated is None and not title and not title_en:
            return web.Response(text="not found", status=404)
        return await self._serve_resolved_cover(validated, title, title_en, platform)

    async def _serve_direct_cover(self, url: URL) -> web.Response:
        key = str(url)
        cached = self._cover_cache.get(key)
        if cached is None:
            if self._cover_negative.get(key, 0) > time.monotonic():
                return web.Response(text="cover unavailable", status=502)
            task = self._cover_inflight.get(key)
            if task is None:
                task = asyncio.create_task(self._load_cover(url))
                self._cover_inflight[key] = task
                task.add_done_callback(lambda _: self._cover_inflight.pop(key, None))
            cached = await asyncio.shield(task)

        if cached is None:
            return web.Response(text="cover unavailable", status=502)
        return self._cover_response(cached)

    async def _serve_resolved_cover(self, url: URL | None, title: str, title_en: str, platform: str) -> web.Response:
        key = str(url) if url is not None else ""
        if key:
            cached = self._cover_cache.get(key)
            if cached is None:
                cached = await self._read_disk_cover(key)
            if cached is not None:
                return self._cover_response(cached)
            if url is not None and self._cover_negative.get(key, 0) <= time.monotonic():
                cached = await self._load_cover(url)
                if cached is not None:
                    return self._cover_response(cached)
        resolve_key = f"resolve:{platform}:{title}:{title_en}"
        cached = self._cover_cache.get(resolve_key)
        if cached is None:
            cached = await self._read_disk_cover(resolve_key)
        if cached is not None:
            if key:
                await self._remember_cover(key, cached)
            return self._cover_response(cached)

        task = self._cover_inflight.get(resolve_key)
        if task is None:
            task = asyncio.create_task(self._resolve_cover_image(key, resolve_key, title, title_en, platform))
            self._cover_inflight[resolve_key] = task
            task.add_done_callback(lambda _task, name=resolve_key: self._cover_inflight.pop(name, None))
        cached = await asyncio.shield(task)
        if cached is None:
            return web.Response(text="cover unavailable", status=502)
        return self._cover_response(cached)

    async def _resolve_cover_image(self, key: str, resolve_key: str, title: str, title_en: str, platform: str):
        await self._ensure_cover_session()
        try:
            urls = await self._game_cover_engine().resolve_urls(
                self._cover_session, title=title, title_en=title_en, platform=platform,
            )
        except Exception as exc:
            _LOGGER.debug("cover resolve failed: %s", exc)
            return None
        fetched = await self._fetch_candidate_urls(urls)
        if fetched is None:
            return None
        await self._remember_cover(resolve_key, fetched)
        if key:
            await self._remember_cover(key, fetched)
        return fetched

    def _cover_response(self, cached: tuple[bytes, str]) -> web.Response:
        body, mime = cached
        return web.Response(body=body, content_type=mime, headers={"Cache-Control": "public, max-age=86400"})

    async def _read_disk_cover(self, key: str) -> tuple[bytes, str] | None:
        path = self._cover_disk_path(key)
        try:
            if not self._cover_disk_pruned:
                async with self._cover_disk_lock:
                    if not self._cover_disk_pruned:
                        await asyncio.to_thread(_prune_cover_disk, path.parent.parent)
                        self._cover_disk_pruned = True
        except OSError:
            pass
        cached = await asyncio.to_thread(_read_cover_disk, path)
        if cached is not None:
            self._cover_cache.set(key, *cached)
        return cached

    async def _remember_cover(self, key: str, cached: tuple[bytes, str]) -> None:
        self._cover_cache.set(key, *cached)
        path = self._cover_disk_path(key)
        try:
            async with self._cover_disk_lock:
                await asyncio.to_thread(self._store_cover_disk, path, cached[0])
        except OSError:
            pass

    async def _fetch_candidate_urls(self, urls: list[str]) -> tuple[bytes, str] | None:
        last_error: Exception | None = None
        for raw in urls:
            try:
                target = _validate_cover_url(raw)
            except ValueError:
                continue
            host = target.raw_host or ""
            _failures, retry_at = self._cover_host_failures.get(host, (0, 0.0))
            if retry_at > time.monotonic():
                continue
            try:
                return await asyncio.wait_for(self._fetch_cover(target), timeout=10)
            except (aiohttp.ClientError, OSError, ValueError, asyncio.TimeoutError) as error:
                last_error = error
                continue
        if last_error is not None:
            _LOGGER.debug("Cover candidates failed: %s", last_error)
        return None

    async def _load_cover(self, url: URL) -> tuple[bytes, str] | None:
        key = str(url)
        path = self._cover_disk_path(key)
        try:
            if not self._cover_disk_pruned:
                async with self._cover_disk_lock:
                    if not self._cover_disk_pruned:
                        await asyncio.to_thread(_prune_cover_disk, path.parent.parent)
                        self._cover_disk_pruned = True
        except OSError:
            pass

        cached = await asyncio.to_thread(_read_cover_disk, path)
        if cached is not None:
            self._cover_cache.set(key, *cached)
            return cached

        cached = await self._fetch_candidate_urls(rewrite_legacy_cover_urls(key))
        if cached is None:
            self._cover_negative[key] = time.monotonic() + _COVER_FAILURE_TTL
            self._cover_negative.move_to_end(key)
            if len(self._cover_negative) > 1024:
                self._cover_negative.popitem(last=False)
            _LOGGER.debug("Cover fetch failed for %s", url.host)
            return None

        self._cover_cache.set(key, *cached)
        try:
            async with self._cover_disk_lock:
                await asyncio.to_thread(self._store_cover_disk, path, cached[0])
        except OSError:
            pass
        return cached

    @staticmethod
    def _store_cover_disk(path: Path, body: bytes) -> None:
        _write_cover_disk(path, body)
        _prune_cover_disk(path.parent.parent)

    async def _fetch_cover(self, url: URL) -> tuple[bytes, str]:
        await self._ensure_cover_session()
        for _ in range(6):
            host = url.raw_host
            failures, retry_at = self._cover_host_failures.get(host, (0, 0))
            now = time.monotonic()
            if retry_at > now:
                raise ValueError("cover host backing off")
            try:
                async with self._cover_session.get(url, allow_redirects=False) as resp:
                    self._cover_host_failures.pop(host, None)
                    if resp.status in {301, 302, 303, 307, 308}:
                        location = resp.headers.get("Location")
                        if not location:
                            raise ValueError("missing cover redirect")
                        url = _validate_cover_url(str(url.join(URL(location))))
                        continue
                    if resp.status != 200 or not resp.content_type.startswith("image/"):
                        raise ValueError(f"invalid cover response ({resp.status}, {resp.content_type})")
                    if resp.content_length is not None and resp.content_length > _COVER_MAX_BYTES:
                        raise ValueError("cover exceeds size limit")

                    body = bytearray()
                    async for chunk in resp.content.iter_chunked(65536):
                        body.extend(chunk)
                        if len(body) > _COVER_MAX_BYTES:
                            raise ValueError("cover exceeds size limit")
                    data = bytes(body)
                    mime = _image_mime(data)
                    if mime is None:
                        raise ValueError("invalid cover image")
                    return data, mime
            except (aiohttp.ClientConnectionError, asyncio.TimeoutError, OSError):
                failures += 1
                delay = min(60, 2 ** min(failures, 6)) if failures >= 2 else 0
                self._cover_host_failures[host] = (failures, time.monotonic() + delay)
                self._cover_host_failures.move_to_end(host)
                if len(self._cover_host_failures) > 256:
                    self._cover_host_failures.popitem(last=False)
                raise
        raise ValueError("too many cover redirects")

    # ── 登录检查 ──────────────────────────

    async def _handle_login_check(self, request: web.Request) -> web.Response:
        try:
            data = await self._qr.check_login_state()
            return _json_ok(data)
        except Exception as exc:
            return _json_error(exc)

    # ── QR 启动 ───────────────────────────

    async def _handle_qr_start(self, _request: web.Request) -> web.Response:
        try:
            data = await self._qr.start_qr_login()
            return _json_ok(data)
        except Exception as exc:
            return _json_error(exc)

    # ── QR 状态 ───────────────────────────

    async def _handle_qr_status(self, request: web.Request) -> web.Response:
        session_id = str(request.query.get("session_id", "")).strip()
        try:
            data = await self._qr.poll_qr_login(session_id=session_id)
            return _json_ok(data)
        except Exception as exc:
            return _json_error(exc)

    # ── QR 停止 ───────────────────────────

    async def _handle_qr_stop(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            body = {}
        session_id = str(body.get("session_id", "")).strip()
        try:
            data = await self._qr.stop_qr_login(session_id=session_id)
            return _json_ok(data)
        except Exception as exc:
            return _json_error(exc)

    # ── QR 图片 ───────────────────────────

    async def _handle_qr_image(self, request: web.Request) -> web.Response:
        session_id = str(request.query.get("session_id", "")).strip()
        try:
            img_bytes, content_type = await self._qr.get_qr_image(session_id=session_id)
            return web.Response(body=img_bytes, content_type=content_type)
        except Exception as exc:
            _LOGGER.warning("QR image fetch failed: %s", exc)
            return _json_error(exc)


# ── JSON 辅助 ─────────────────────────────

def _json_ok(data: object) -> web.Response:
    import json
    return web.json_response({"status": "success", "data": data})


def _json_error(exc: Exception, status: int = 500) -> web.Response:
    import json
    return web.json_response(
        {"status": "error", "message": str(exc)},
        status=status,
    )
