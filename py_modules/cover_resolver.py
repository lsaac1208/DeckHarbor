"""Universal cover resolution and installed-library repair.

Zero-key sources: Steam store search, Nintendo eShop TitleDB, and Libretro
Named_Boxarts. SteamGridDB is used only when an API key is configured.
"""

from __future__ import annotations

import asyncio
import gzip
import inspect
import json
import logging
import os
import re
import tempfile
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import aiohttp

from cloud._utils import steamos_ssl_context

_LOGGER = logging.getLogger("NewFreedeck")
_RESOLVE_SEMAPHORE = asyncio.Semaphore(4)
_NEGATIVE_TTL = 600
_NEGATIVE_LIMIT = 2048
_INDEX_TTL = 30 * 24 * 60 * 60
_INDEX_MAX_BYTES = 40 * 1024 * 1024
_IMAGE_MAX_BYTES = 5 * 1024 * 1024
_APPID_MAX = 4294967295

_CN_EDITIONS = (
    "数字豪华版", "豪华版", "年度版", "完全版", "传奇版", "中文版", "汉化版",
    "重制版", "终极版", "黄金版", "典藏版", "整合版",
)
_EN_EDITIONS = (
    "digital deluxe edition",
    "deluxe edition",
    "legend edition",
    "special edition",
    "complete edition",
    "ultimate edition",
    "game of the year",
    "goty",
    "remastered",
)
_STEAM_MIRRORS = (
    "shared.akamai.steamstatic.com",
    "shared.fastly.steamstatic.com",
    "cdn.cloudflare.steamstatic.com",
    "media.st.dl.eccdnx.com",
)
_STEAM_HOST_SUFFIXES = (".steamstatic.com", ".eccdnx.com", ".akamaihd.net")
_GRID_EXTS = ("jpg", "jpeg", "png", "webp")
_REGION_TAGS = ("(USA)", "(World)", "(Europe)", "(Asia)", "(Japan)")
_LIBRETRO_REPOS = {
    "ps1": "Sony_-_PlayStation",
    "ps2": "Sony_-_PlayStation_2",
    "ps3": "Sony_-_PlayStation_3",
    "psp": "Sony_-_PlayStation_Portable",
    "gba": "Nintendo_-_Game_Boy_Advance",
    "nds": "Nintendo_-_Nintendo_DS",
    "3ds": "Nintendo_-_Nintendo_3DS",
    "fc": "Nintendo_-_Nintendo_Entertainment_System",
    "md": "Sega_-_Mega_Drive_-_Genesis",
    "sfc": "Nintendo_-_Super_Nintendo_Entertainment_System",
    "gc": "Nintendo_-_GameCube",
    "wii": "Nintendo_-_Wii",
    "arcade": "MAME",
}
_PLATFORM_ALIASES = {
    "ns": "switch",
    "nintendo switch": "switch",
    "playstation": "ps1",
    "psx": "ps1",
    "playstation 2": "ps2",
    "playstation 3": "ps3",
    "playstation portable": "psp",
    "game boy advance": "gba",
    "nintendo ds": "nds",
    "nintendo 3ds": "3ds",
    "nes": "fc",
    "famicom": "fc",
    "snes": "sfc",
    "super nintendo": "sfc",
    "genesis": "md",
    "mega drive": "md",
    "gamecube": "gc",
    "game cube": "gc",
    "mame": "arcade",
    "steam": "pc",
    "windows": "pc",
}
_SWITCH_HINTS = (
    "switch", "nintendo", "任天堂", "塞尔达", "zelda", "马里奥", "mario",
    "宝可梦", "pokemon", "pokémon", "喷射战士", "splatoon",
    "星之卡比", "kirby", "路易吉", "luigi", "火焰纹章", "fire emblem",
    "蓓优妮塔", "bayonetta", "异度神剑", "xenoblade", "动物森友会", "animal crossing",
)
_T2S_TABLE = str.maketrans(
    "薩爾達傳說現國淚馬奧寶夢劍盾戰鬥龍獸獵聖紋風華麗終極無雙誌異機動鋼鐵惡靈危樓優實況勝貝爭賽車啟錄騎餓衛發覺版進化裝備彈頭羅級瑪莉歐銀會噴亂別製紙恐懼數位紀念開關門擊飛躍遊戲歷險號拳霸環隻師盜鏢贖輻軸條島驚靜嶺潛諜軌跡蘇蒼閃東審判逆轉論命運憶鎖鏈鍊萊菲亞械紀際節塊俄奇鬼電鐵鼓開動時雙騎藍杯殺戮尖倖員語瑞饑屍毀滅競線漫",
    "萨尔达传说现国泪马奥宝梦剑盾战斗龙兽猎圣纹风华丽终极无双志异机动钢铁恶灵危楼优实况胜贝争赛车启录骑饿卫发觉版进化装备弹头罗级玛莉欧银会喷乱别制纸恐惧数位纪念开关门击飞跃游戏历险号拳霸环只师盗镖赎辐轴条岛惊静岭潜谍轨迹苏苍闪东审判逆转论命运忆锁链链莱菲亚械纪际节块俄奇鬼电铁鼓开动时双骑蓝杯杀戮尖幸员语瑞饥尸毁灭竞线漫",
)
_CN_HK_SYNONYMS = (
    ("萨尔达", "塞尔达"),
    ("马力欧", "马里奥"),
    ("玛利欧", "马里奥"),
    ("魔物猎人", "怪物猎人"),
    ("潜龙谍影", "合金装备"),
    ("恶灵古堡", "生化危机"),
    ("太空战士", "最终幻想"),
    ("圣火降魔录", "火焰纹章"),
    ("火焰之纹章", "火焰纹章"),
    ("猎天使魔女", "蓓优妮塔"),
    ("斯普拉遁", "喷射战士"),
    ("跑车浪漫旅", "gt赛车"),
    ("实况足球", "实况足球"),
)
_CN_EXACT_EN_ALIASES = {
    "gt赛车": "Gran Turismo",
    "跑车浪漫旅": "Gran Turismo",
    "实况足球": "Pro Evolution Soccer",
    "胜利十一人": "Winning Eleven",
    "魂斗罗": "Contra",
    "超级马里奥": "Super Mario Bros",
    "马里奥赛车": "Mario Kart",
    "拳皇": "The King of Fighters",
    "街头霸王": "Street Fighter",
    "恶魔城": "Castlevania",
    "合金装备": "Metal Gear Solid",
    "生化危机": "Resident Evil",
    "最终幻想": "Final Fantasy",
    "战神": "God of War",
    "牧场物语": "Harvest Moon",
    "仁王": "Nioh",
}
_USER_AGENT = "DeckHarbor-CoverResolver"


def clean_title_candidates(title: str = "", title_en: str = "") -> list[str]:
    """Best-first search strings with edition, bracket, and subtitle noise removed."""
    parts: list[str] = []
    for raw in (title, title_en):
        text = unicodedata.normalize("NFKC", raw or "")
        for part in re.split(r"\s*/\s*", text):
            part = part.strip()
            if part:
                parts.append(part)
    primary: list[str] = []
    secondary: list[str] = []
    for part in parts:
        cleaned = _strip_title_noise(part)
        if not cleaned:
            continue
        primary.append(cleaned)
        head = _subtitle_head(cleaned)
        if head and head.casefold() != cleaned.casefold():
            head = _strip_title_noise(head)
            if head:
                secondary.append(head)
    # Only map exact Chinese title (or franchise+number like "仁王3" / "GT赛车") to English for retro indexes
    if primary and not title_en:
        folded = _norm_match(primary[0]).replace(" ", "")
        for zh_key, en_name in _CN_EXACT_EN_ALIASES.items():
            if folded == zh_key:
                secondary.append(en_name)
                break
            m = re.fullmatch(re.escape(zh_key) + r"(\d+)", folded)
            if m:
                secondary.append(f"{en_name} {m.group(1)}")
                break
    return _dedupe(primary + secondary)


def find_steam_grid_file(appid: int | str, home: str | Path | None = None) -> Path | None:
    """Return a local Steam library grid image for appid, or None."""
    return _find_steam_asset(appid, ("p", ""), home)


def find_steam_wide_grid_file(appid: int | str, home: str | Path | None = None) -> Path | None:
    """Return the local Steam wide horizontal capsule ({appid}.{ext}, Home Screen slot #1)."""
    return _find_steam_asset(appid, ("",), home)


def find_steam_hero_file(appid: int | str, home: str | Path | None = None) -> Path | None:
    """Return the local Steam hero banner ({appid}_hero.{ext})."""
    return _find_steam_asset(appid, ("_hero",), home)


def _find_steam_asset(appid: int | str, suffixes: tuple[str, ...], home: str | Path | None = None) -> Path | None:
    text = _appid_text(appid)
    if text is None:
        return None
    root = _steam_home(home) / ".local" / "share" / "Steam" / "userdata"
    try:
        if not root.is_dir():
            return None
        users = [path for path in root.iterdir() if path.is_dir()]
    except OSError:
        return None
    for suffix in suffixes:
        matches: list[Path] = []
        for user in users:
            grid = user / "config" / "grid"
            try:
                if not grid.is_dir() or grid.is_symlink():
                    continue
            except OSError:
                continue
            for ext in _GRID_EXTS:
                matches.append(grid / f"{text}{suffix}.{ext}")
        found = _newest_safe_grid(matches)
        if found is not None:
            return found
    return None


def rewrite_legacy_cover_urls(url: str) -> list[str]:
    """Ordered fetch candidates for a legacy cover URL."""
    raw = str(url or "").strip()
    if not raw:
        return []
    parsed = urlsplit(raw)
    host = (parsed.hostname or "").lower()
    libretro = _rewrite_libretro(raw, host, parsed.path)
    if libretro:
        return libretro
    steam = _rewrite_steam(raw, host, parsed.path)
    if steam:
        return steam
    return [raw]


def emulator_icon_url(platform: str) -> str:
    platform = str(platform or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9]{1,16}", platform):
        return ""
    root = Path(__file__).resolve().parents[1]
    names = (
        root / "defaults" / "emulator_assets" / f"{platform}.webp",
        root / "dist" / "emulator_icons" / f"{platform}.webp",
    )
    if any(path.is_file() for path in names):
        return f"http://127.0.0.1:20065/emulator_icons/{platform}.webp"
    return ""


class CoverResolver:
    def __init__(
        self,
        state_dir: Path,
        sgdb_key_getter: Callable[[], str] | None = None,
        home: Path | None = None,
    ):
        self.state_dir = Path(state_dir)
        self._sgdb_key_getter = sgdb_key_getter
        self.home = Path(home) if home is not None else None
        self._resolved: dict[str, str] | None = None
        self._negative = _NegativeCache(_NEGATIVE_TTL, _NEGATIVE_LIMIT)
        self._locks: dict[str, asyncio.Lock] = {}

    async def resolve_urls(
        self,
        session: aiohttp.ClientSession,
        *,
        title: str = "",
        title_en: str = "",
        platform: str = "",
    ) -> list[str]:
        key = _resolve_key(platform, title, title_en)
        cached = self._persistent_get(key)
        if cached:
            expanded = rewrite_legacy_cover_urls(cached)
            return expanded or [cached]
        if self._negative.hit(key):
            return []
        candidates = clean_title_candidates(title, title_en)
        if not candidates:
            self._negative.add(key)
            return []
        urls = await self._from_sgdb(session, candidates)
        if not urls:
            urls = await self._from_platform(session, platform, title, title_en, candidates)
        if not urls:
            self._negative.add(key)
            return []
        primary = next((item for item in urls if str(item).startswith("https://")), "")
        if primary:
            self._persistent_put(key, primary)
        return urls

    async def repair_installed_covers(
        self,
        fetch_cover_fn,
        *,
        home=None,
        force: bool = False,
    ) -> dict:
        from installed_games import load_installed_games, save_installed_games

        home_path = Path(home) if home is not None else self.home
        games = load_installed_games()
        stats = {"total": len(games), "already_ok": 0, "repaired": 0, "failed": 0, "updated_records": 0}
        changed = False
        timeout = aiohttp.ClientTimeout(total=45, connect=8)
        connector = aiohttp.TCPConnector(ssl=steamos_ssl_context(), limit=8)
        try:
            async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
                for game in games:
                    before = str(game.get("cover_url") or "")
                    try:
                        outcome = await self._repair_one(session, game, fetch_cover_fn, home_path, force)
                    except Exception as exc:
                        _LOGGER.debug("cover repair failed for %s: %s", game.get("game_id"), exc)
                        outcome = "failed"
                    stats[outcome] += 1
                    if str(game.get("cover_url") or "") != before:
                        stats["updated_records"] += 1
                        changed = True
        finally:
            if not connector.closed:
                await connector.close()
        if changed:
            save_installed_games(games)
        return stats

    async def _repair_one(self, session, game: dict, fetch_cover_fn, home, force: bool) -> str:
        if (
            game.get("manual_cover")
            or "cover_url" in (game.get("manual_overrides") or ())
        ) and game.get("cover_url"):
            return "already_ok"
        cover = str(game.get("cover_url") or "").strip()
        platform = str(game.get("platform") or "").strip()
        title = str(game.get("title") or game.get("title_zh") or "")
        title_en = str(game.get("title_en") or "")
        appid = _appid_int(game.get("steam_appid"))
        if _is_emulator(game):
            if cover.startswith("http://127.0.0.1:20065/emulator_icons/"):
                return "already_ok"
            icon = emulator_icon_url(platform)
            if icon and not cover:
                game["cover_url"] = icon
                return "repaired"
        grid = find_steam_grid_file(appid, home) if appid else None
        wide = find_steam_wide_grid_file(appid, home) if appid else None
        hero = find_steam_hero_file(appid, home) if appid else None
        local = f"http://127.0.0.1:20065/proxy/steam_grid/{appid}" if appid else ""
        portrait_changed = False
        wide_changed = False

        if grid is None or force:
            urls = await self.resolve_urls(session, title=title, title_en=title_en, platform=platform)
            payload, chosen = await self._fetch_first_image(urls, fetch_cover_fn)
            if payload is None or not chosen:
                if grid is None:
                    return "failed"
            else:
                data, ext = payload
                wrote = False
                if appid:
                    target_dir = _grid_dir_for_write(home, grid or wide or hero)
                    if target_dir is not None:
                        target = target_dir / f"{appid}p.{ext}"
                        _atomic_bytes(target, data)
                        grid = target
                        wrote = True
                new_cover = local if (wrote and local) else _proxied_cover(chosen, title, title_en, platform, appid)
                if cover != new_cover or wrote:
                    game["cover_url"] = new_cover
                    portrait_changed = True
        elif cover != local and local:
            game["cover_url"] = local
            portrait_changed = True

        # Ensure Steam Home Screen Slot #1 horizontal wide capsule ({appid}.{ext}) exists!
        if appid and (wide is None or force):
            target_dir = _grid_dir_for_write(home, wide or grid or hero)
            if target_dir is not None:
                wide_urls = await self.resolve_wide_urls(session, title=title, title_en=title_en, platform=platform)
                wide_payload, _ = await self._fetch_first_image(wide_urls, fetch_cover_fn)
                if wide_payload is not None:
                    w_data, w_ext = wide_payload
                    _atomic_bytes(target_dir / f"{appid}.{w_ext}", w_data)
                    wide_changed = True
                    if hero is None:
                        _atomic_bytes(target_dir / f"{appid}_hero.{w_ext}", w_data)
                else:
                    fallback_src = hero or grid
                    if fallback_src is not None and fallback_src.is_file():
                        fb_payload = _image_payload(fallback_src.read_bytes())
                        if fb_payload is not None:
                            fb_data, fb_ext = fb_payload
                            _atomic_bytes(target_dir / f"{appid}.{fb_ext}", fb_data)
                            wide_changed = True

        if portrait_changed or wide_changed:
            return "repaired"
        return "already_ok"

    async def _fetch_first_image(self, urls: list[str], fetch_cover_fn) -> tuple[tuple[bytes, str] | None, str]:
        for url in urls:
            try:
                result = fetch_cover_fn(url)
                if inspect.isawaitable(result):
                    result = await result
            except Exception:
                continue
            payload = _image_payload(result)
            if payload is not None:
                return payload, url
        return None, ""

    async def resolve_wide_urls(
        self,
        session: aiohttp.ClientSession,
        *,
        title: str = "",
        title_en: str = "",
        platform: str = "",
    ) -> list[str]:
        """Resolve landscape wide capsule URLs for Steam Home Screen Slot #1 ({appid}.{ext})."""
        candidates = clean_title_candidates(title, title_en)
        if not candidates:
            return []
        kind = _canon_platform(platform)
        if kind == "switch" or (not kind and _looks_switch(title, title_en, *candidates)):
            urls = await self._from_switch(session, candidates, prefer_banner=True)
            if urls:
                return urls
        steam_wide = await self._from_steam(session, candidates, wide=True)
        if steam_wide:
            return steam_wide
        if kind != "switch" and _looks_switch(title, title_en, *candidates):
            return await self._from_switch(session, candidates, prefer_banner=True)
        return []

    async def _from_platform(self, session, platform: str, title: str, title_en: str, candidates: list[str]) -> list[str]:
        kind = _canon_platform(platform)
        if kind == "switch":
            urls = await self._from_switch(session, candidates)
            return urls or await self._from_steam(session, candidates)
        if kind in _LIBRETRO_REPOS:
            urls = await self._from_libretro(session, kind, candidates)
            return urls or await self._from_steam(session, candidates)
        urls = await self._from_steam(session, candidates)
        if urls or kind in {"pc", "pool"}:
            return urls
        if _looks_switch(title, title_en, *candidates):
            return await self._from_switch(session, candidates)
        return []

    async def _from_sgdb(self, session, candidates: list[str]) -> list[str]:
        key = ""
        if self._sgdb_key_getter is not None:
            try:
                key = str(self._sgdb_key_getter() or "").strip()
            except Exception:
                key = ""
        if not key:
            return []
        headers = {"Authorization": f"Bearer {key}"}
        for query in candidates[:3]:
            try:
                found = await self._get_json(
                    session,
                    "https://www.steamgriddb.com/api/v2/search/autocomplete/" + quote(query, safe=""),
                    headers,
                )
            except Exception:
                continue
            rows = found.get("data") if isinstance(found, dict) else None
            if not rows:
                continue
            game_id = rows[0].get("id")
            if not game_id:
                continue
            grids = await self._sgdb_grids(session, headers, game_id)
            urls = [str(row.get("url")) for row in grids if str(row.get("url") or "").startswith("https://")]
            if urls:
                return urls[:4]
        return []

    async def _sgdb_grids(self, session, headers, game_id) -> list:
        sized = f"https://www.steamgriddb.com/api/v2/grids/game/{game_id}?dimensions=600x900"
        try:
            payload = await self._get_json(session, sized, headers)
        except Exception:
            payload = {}
        rows = payload.get("data") if isinstance(payload, dict) else None
        if rows:
            return rows
        try:
            payload = await self._get_json(session, f"https://www.steamgriddb.com/api/v2/grids/game/{game_id}", headers)
        except Exception:
            return []
        rows = payload.get("data") if isinstance(payload, dict) else None
        return rows or []

    async def _from_switch(self, session, candidates: list[str], *, prefer_banner: bool = False) -> list[str]:
        entries = await self._switch_entries(session)
        best_entry: list[str] | None = None
        best_score = 0.0
        for row in entries:
            name = row[0]
            for candidate in candidates:
                score = _similarity(candidate, name)
                if score > best_score:
                    best_score = score
                    best_entry = row
        if not best_entry or best_score < 0.8:
            return []
        icon = _nintendo_icon(best_entry[1]) if len(best_entry) >= 2 else ""
        banner = _nintendo_icon(best_entry[2]) if len(best_entry) >= 3 else ""
        ordered = [banner, icon] if prefer_banner else [icon, banner]
        return _dedupe_urls([u for u in ordered if u])

    async def _switch_entries(self, session) -> list[list[str]]:
        async with self._lock("switch"):
            if hasattr(self, "_switch_mem") and self._switch_mem:
                return self._switch_mem
            cached = _read_index(self.state_dir / "cache" / "cover_indexes" / "switch_titles.json")
            cached_entries = [list(item) for item in (cached.get("entries") or []) if isinstance(item, list) and len(item) >= 2] if isinstance(cached, dict) else []
            if cached and _index_fresh(cached) and cached.get("v") == 2 and cached_entries:
                self._switch_mem = cached_entries
                return cached_entries
            # Prefer bundled compact gzip Switch eShop index (0ms offline, ~23k HK+US titles) when available
            bundled = _read_bundled_switch_index()
            if bundled:
                self._switch_mem = bundled
                return bundled
            entries = await self._download_switch(session)
            if entries:
                _write_json(self.state_dir / "cache" / "cover_indexes" / "switch_titles.json", {
                    "v": 2,
                    "fetched_at": time.time(),
                    "entries": entries,
                })
                self._switch_mem = entries
                return entries
            return cached_entries

    async def _download_switch(self, session) -> list[list[str]]:
        entries: list[list[str]] = []
        seen: set[tuple[str, str]] = set()
        for name in ("HK.zh.json", "US.en.json"):
            payload = None
            for base in (
                f"https://raw.githubusercontent.com/blawar/titledb/master/{name}",
                f"https://gcore.jsdelivr.net/gh/blawar/titledb@master/{name}",
            ):
                try:
                    payload = await self._get_json(session, base, total_timeout=90)
                    break
                except Exception as exc:
                    _LOGGER.debug("switch titledb %s (%s) failed: %s", name, base, exc)
            if payload is None:
                continue
            for norm, icon in _iter_titledb(payload):
                key = (norm, icon)
                if key in seen:
                    continue
                seen.add(key)
                entries.append([norm, icon])
        return entries

    async def _from_libretro(self, session, platform: str, candidates: list[str]) -> list[str]:
        repo = _LIBRETRO_REPOS[platform]
        files = await self._libretro_files(session, platform, repo)
        scored: list[tuple[float, int, str]] = []
        for filename in files:
            base = str(filename).rsplit("/", 1)[-1]
            stem = base.rsplit(".", 1)[0]
            rank = _region_rank(base)
            best_score = max((_similarity(candidate, stem) for candidate in candidates), default=0.0)
            if best_score < 0.8:
                continue
            scored.append((best_score, -rank, base))
        if not scored:
            return []
        scored.sort(reverse=True)
        urls: list[str] = []
        for _, _, base in scored[:3]:
            encoded = quote(base, safe="(),.-_'")
            urls.append(f"https://gcore.jsdelivr.net/gh/libretro-thumbnails/{repo}@master/Named_Boxarts/{encoded}")
            urls.append(f"https://raw.githubusercontent.com/libretro-thumbnails/{repo}/master/Named_Boxarts/{encoded}")
            urls.append(f"https://testingcf.jsdelivr.net/gh/libretro-thumbnails/{repo}@master/Named_Boxarts/{encoded}")
        return _dedupe_urls(urls)

    async def _libretro_files(self, session, platform: str, repo: str) -> list[str]:
        async with self._lock(f"libretro:{platform}"):
            path = self.state_dir / "cache" / "cover_indexes" / f"libretro_{platform}.json"
            cached = _read_index(path)
            if cached and _index_fresh(cached) and cached.get("files") and cached.get("v") == 2:
                return [str(item) for item in cached["files"]]
            files = await self._download_libretro(session, repo)
            if files:
                _write_json(path, {"v": 2, "fetched_at": time.time(), "files": files})
                return files
            stale = cached.get("files") if isinstance(cached, dict) else None
            return [str(item) for item in stale or []]

    async def _download_libretro(self, session, repo: str) -> list[str]:
        master_url = f"https://api.github.com/repos/libretro-thumbnails/{repo}/git/trees/master"
        master = await self._get_json(session, master_url)
        sha = ""
        for node in master.get("tree") or []:
            if isinstance(node, dict) and node.get("path") == "Named_Boxarts" and node.get("type") == "tree":
                sha = str(node.get("sha") or "")
                break
        if not sha:
            return []
        blobs = await self._get_json(session, f"https://api.github.com/repos/libretro-thumbnails/{repo}/git/trees/{sha}")
        files = []
        for node in blobs.get("tree") or []:
            if not isinstance(node, dict) or node.get("type") != "blob":
                continue
            # Skip git symlinks (mode 120000); raw.githubusercontent returns symlink target text instead of PNG bytes.
            if str(node.get("mode") or "") == "120000":
                continue
            name = str(node.get("path") or "")
            if name.lower().endswith(".png"):
                files.append(name)
        return files

    async def _from_steam(self, session, candidates: list[str], *, wide: bool = False) -> list[str]:
        best = None
        best_score = 0.0
        for query in candidates[:4]:
            url = (
                "https://store.steampowered.com/api/storesearch/?term="
                + quote(query)
                + "&l=schinese&cc=CN"
            )
            try:
                payload = await self._get_json(session, url)
            except Exception as exc:
                _LOGGER.debug("steam store search failed: %s", exc)
                continue
            items = payload.get("items") if isinstance(payload, dict) else None
            if not isinstance(items, list):
                continue
            for index, item in enumerate(items[:8]):
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                name = str(item.get("name") or "")
                score = max((_similarity(candidate, name) for candidate in candidates), default=0.0)
                score += max(0.0, 0.06 - index * 0.01)
                if index == 0 and len(_norm_match(query)) >= 3:
                    score = max(score, 0.82)
                if score > best_score:
                    best_score = score
                    best = item
            if best_score >= 0.98:
                break
        if not best or best_score < 0.8:
            return []
        appid = int(best["id"])
        if wide:
            urls = [
                f"https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{appid}/header.jpg",
                f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{appid}/header.jpg",
                f"https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}/header.jpg",
                f"https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{appid}/library_hero.jpg",
            ]
        else:
            urls = [
                f"https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{appid}/library_600x900.jpg",
                f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{appid}/library_600x900.jpg",
                f"https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{appid}/header.jpg",
            ]
        tiny = str(best.get("tiny_image") or "")
        if tiny.startswith("https://"):
            urls.append(tiny)
        return urls

    async def _get_json(self, session, url: str, headers: dict | None = None, *, total_timeout: int = 45):
        request_headers = {"User-Agent": _USER_AGENT, "Accept": "application/json"}
        if headers:
            request_headers.update(headers)
        async with _RESOLVE_SEMAPHORE:
            async with session.get(url, headers=request_headers, allow_redirects=True, timeout=aiohttp.ClientTimeout(total=total_timeout, connect=10, sock_read=30)) as resp:
                if getattr(resp, "status", 0) != 200:
                    raise ValueError(f"http {getattr(resp, 'status', 0)}")
                if hasattr(resp, "read"):
                    raw = await resp.read()
                    if len(raw) > _INDEX_MAX_BYTES:
                        raise ValueError("index too large")
                    data = json.loads(raw.decode("utf-8-sig"))
                else:
                    data = await resp.json(content_type=None)
        if isinstance(data, dict):
            return data
        if isinstance(data, list):
            return {"data": data}
        raise ValueError("unexpected json")

    def _lock(self, name: str) -> asyncio.Lock:
        lock = self._locks.get(name)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[name] = lock
        return lock

    def _persistent_get(self, key: str) -> str:
        value = self._load_resolved().get(key) or ""
        return value if str(value).startswith("https://") else ""

    def _persistent_put(self, key: str, url: str) -> None:
        data = self._load_resolved()
        data[key] = url
        _write_json(self.state_dir / "cache" / "cover_resolved.json", data)

    def _load_resolved(self) -> dict[str, str]:
        if self._resolved is not None:
            return self._resolved
        path = self.state_dir / "cache" / "cover_resolved.json"
        payload = _read_index(path)
        self._resolved = payload if isinstance(payload, dict) else {}
        return self._resolved


class _NegativeCache:
    def __init__(self, ttl: float, limit: int):
        self.ttl = ttl
        self.limit = limit
        self._items: OrderedDict[str, float] = OrderedDict()

    def hit(self, key: str) -> bool:
        expiry = self._items.get(key)
        if expiry is None:
            return False
        if expiry <= time.monotonic():
            self._items.pop(key, None)
            return False
        self._items.move_to_end(key)
        return True

    def add(self, key: str) -> None:
        self._items[key] = time.monotonic() + self.ttl
        self._items.move_to_end(key)
        while len(self._items) > self.limit:
            self._items.popitem(last=False)


def _strip_title_noise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    previous = None
    while previous != text:
        previous = text
        text = re.sub(r"\[[^\]]*\]", " ", text)
        text = re.sub(r"【[^】]*】", " ", text)
        text = re.sub(r"\([^)]*\)", " ", text)
        text = re.sub(r"（[^）]*）", " ", text)
        text = re.sub(r"(?i)(?<![A-Za-z0-9])(?:ver\.?|v)\s*\d+(?:\.\d+){0,3}\b", " ", text)
        for suffix in _CN_EDITIONS:
            text = re.sub(rf"{re.escape(suffix)}\s*$", " ", text)
        for suffix in _EN_EDITIONS:
            text = re.sub(rf"(?i)\b{re.escape(suffix)}\b\s*$", " ", text)
        text = re.sub(r"\s+", " ", text).strip(" -_：:")
    return text


def _subtitle_head(text: str) -> str:
    for separator in ("：", ":", " - "):
        if separator in text:
            return text.split(separator, 1)[0].strip()
    return ""


def _dedupe(items: list[str]) -> list[str]:
    result = []
    seen = set()
    for item in items:
        cleaned = re.sub(r"\s+", " ", item).strip()
        key = cleaned.casefold()
        if cleaned and key not in seen:
            seen.add(key)
            result.append(cleaned)
    return result


def _appid_text(appid: int | str) -> str | None:
    if isinstance(appid, bool) or appid is None:
        return None
    if isinstance(appid, str):
        token = appid.strip()
        if not re.fullmatch(r"[0-9]+", token):
            return None
        try:
            value = int(token)
        except ValueError:
            return None
    else:
        try:
            if isinstance(appid, float) and not appid.is_integer():
                return None
            value = int(appid)
        except (TypeError, ValueError):
            return None
    if value < 1 or value > _APPID_MAX:
        return None
    return str(value)


def _appid_int(value) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return 0
    text = _appid_text(value)
    return int(text) if text is not None else 0


def _steam_home(home: str | Path | None) -> Path:
    if home is not None and str(home).strip():
        return Path(home)
    env = os.environ.get("DECKY_USER_HOME") or os.environ.get("HOME") or str(Path.home())
    return Path(env)


def _safe_grid_file(path: Path) -> bool:
    try:
        if not path.is_file():
            return False
        grid_dir = path.parent
        if path.is_symlink():
            resolved = path.resolve()
            resolved.relative_to(grid_dir.resolve())
        return True
    except (OSError, ValueError):
        return False


def _newest_safe_grid(paths: list[Path]) -> Path | None:
    valid: list[tuple[int, Path]] = []
    for path in paths:
        if not _safe_grid_file(path):
            continue
        try:
            valid.append((path.stat().st_mtime_ns, path))
        except OSError:
            continue
    if not valid:
        return None
    valid.sort(key=lambda item: item[0], reverse=True)
    return valid[0][1]


def _rewrite_libretro(url: str, host: str, path: str) -> list[str]:
    if host == "thumbnails.libretro.com":
        parts = [unquote(part) for part in path.split("/") if part]
        if len(parts) < 3:
            return []
        system, folder, filename = parts[0], parts[1], parts[-1]
        stem = filename.rsplit(".", 1)[0]
        repo = system.replace(" ", "_")
        png_name = stem + ".png"
        ordered = [
            _https("gcore.jsdelivr.net", ("gh", "libretro-thumbnails", f"{repo}@master", folder, png_name), safe="(),.-_'@"),
            _https("raw.githubusercontent.com", ("libretro-thumbnails", repo, "master", folder, png_name), safe="(),.-_'"),
            _https("testingcf.jsdelivr.net", ("gh", "libretro-thumbnails", f"{repo}@master", folder, png_name), safe="(),.-_'@"),
            _https("thumbnails.libretro.com", (system, folder, png_name), safe="(),.-_'"),
            url,
        ]
        return _dedupe_urls(ordered)
    if host == "raw.githubusercontent.com":
        parts = [unquote(part) for part in path.split("/") if part]
        if len(parts) >= 5 and parts[0] == "libretro-thumbnails" and parts[2] == "master":
            repo, folder, filename = parts[1], parts[3], parts[-1]
            ordered = [
                _https("gcore.jsdelivr.net", ("gh", "libretro-thumbnails", f"{repo}@master", folder, filename), safe="(),.-_'@"),
                _https("raw.githubusercontent.com", ("libretro-thumbnails", repo, "master", folder, filename), safe="(),.-_'"),
                _https("testingcf.jsdelivr.net", ("gh", "libretro-thumbnails", f"{repo}@master", folder, filename), safe="(),.-_'@"),
                url,
            ]
            return _dedupe_urls(ordered)
    return []


def _rewrite_steam(url: str, host: str, path: str) -> list[str]:
    if not host or not any(host.endswith(suffix) for suffix in _STEAM_HOST_SUFFIXES):
        return []
    match = re.search(r"/apps/(\d+)/(library_600x900|header)\.(jpg|jpeg|png|webp)$", path, re.I)
    if not match:
        return []
    prefix = path[:match.start(2)]
    kind = match.group(2).lower()
    ext = match.group(3).lower()
    names = [f"{kind}.{ext}"]
    if kind == "library_600x900":
        names.append("header.jpg")
    elif names[0] != "header.jpg":
        names.append("header.jpg")
    hosts = []
    for item in (host, *_STEAM_MIRRORS):
        if item not in hosts:
            hosts.append(item)
    ordered = [url]
    for name in names:
        for mirror in hosts:
            ordered.append(f"https://{mirror}{prefix}{name}")
    return _dedupe_urls(ordered)


def _https(host: str, segments: tuple[str, ...], *, safe: str = "") -> str:
    return "https://" + host + "/" + "/".join(quote(segment, safe=safe) for segment in segments)


def _dedupe_urls(items: list[str]) -> list[str]:
    result = []
    for item in items:
        if item and item not in result:
            result.append(item)
    return result


def _canon_platform(platform: str) -> str:
    text = unicodedata.normalize("NFKC", platform or "").strip().casefold()
    return _PLATFORM_ALIASES.get(text, text)


def _looks_switch(*parts: str) -> bool:
    blob = " ".join(parts).casefold()
    return any(hint in blob for hint in _SWITCH_HINTS)


def _resolve_key(platform: str, title: str, title_en: str) -> str:
    def norm(value: str) -> str:
        return unicodedata.normalize("NFKC", value or "").strip().casefold()
    return "\t".join((norm(platform), norm(title), norm(title_en)))


def _norm_match(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").translate(_T2S_TABLE).casefold()
    for src, dst in _CN_HK_SYNONYMS:
        if src in text:
            text = text.replace(src, dst)
    text = re.sub(r"\[[^\]]*\]|【[^】]*】|\([^)]*\)|（[^）]*）", " ", text)
    text = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _cjk_compact(text: str) -> str:
    return text.replace(" ", "")


def _similarity(query: str, candidate: str) -> float:
    left = _norm_match(query)
    right = _norm_match(candidate)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    # CJK-aware space-insensitive exact / substring / bigram overlap
    left_c = _cjk_compact(left)
    right_c = _cjk_compact(right)
    if left_c == right_c:
        return 0.99
    if any("\u4e00" <= ch <= "\u9fff" for ch in left_c) and len(left_c) >= 3:
        if left_c in right_c or right_c in left_c:
            ratio = min(len(left_c), len(right_c)) / max(len(left_c), len(right_c))
            if ratio >= 0.45:
                return 0.88 + 0.08 * ratio
        left_bg = {left_c[i:i + 2] for i in range(len(left_c) - 1)}
        right_bg = {right_c[i:i + 2] for i in range(len(right_c) - 1)}
        if left_bg and right_bg:
            cjk_score = len(left_bg & right_bg) / len(left_bg)
            if cjk_score >= 0.7:
                return 0.78 + 0.16 * cjk_score
    left_tokens = left.split()
    right_tokens = set(right.split())
    if left_tokens and all(token in right_tokens for token in left_tokens):
        ratio = len(left_tokens) / max(len(right_tokens), 1)
        return 0.85 + 0.10 * ratio
    if left in right or right in left:
        return 0.86
    if not left_tokens:
        return 0.0
    overlap = len(set(left_tokens) & right_tokens)
    return overlap / len(left_tokens) * 0.8


def _region_rank(filename: str) -> int:
    upper = filename.upper()
    for index, tag in enumerate(_REGION_TAGS):
        if tag.upper() in upper:
            return index
    return len(_REGION_TAGS)


def _iter_titledb(payload: Any):
    values: list
    if isinstance(payload, dict):
        values = [item for item in payload.values() if isinstance(item, dict)]
        if not values and payload.get("name"):
            values = [payload]
    elif isinstance(payload, list):
        values = [item for item in payload if isinstance(item, dict)]
    else:
        return
    for item in values:
        name = str(item.get("name") or item.get("title") or "").strip()
        icon = _nintendo_icon(str(item.get("iconUrl") or item.get("icon") or ""))
        norm = _norm_match(name)
        if norm and icon:
            yield norm, icon


def _nintendo_icon(icon: str) -> str:
    icon = icon.strip()
    if icon.startswith("//"):
        icon = "https:" + icon
    if icon.startswith("https://"):
        return icon
    if re.fullmatch(r"[A-Za-z0-9_-]{8,}", icon):
        return f"https://img-eshop.cdn.nintendo.net/i/{icon}.jpg"
    return ""


def _is_emulator(game: dict) -> bool:
    gid = str(game.get("game_id") or "")
    game_type = str(game.get("game_type") or "")
    title = str(game.get("title") or game.get("title_zh") or "")
    return gid.endswith("_emulator") or game_type in {"emulator_tool", "emulator"} or title.endswith("模拟器")


def _image_payload(result) -> tuple[bytes, str] | None:
    data = b""
    if isinstance(result, (bytes, bytearray)):
        data = bytes(result)
    elif isinstance(result, (tuple, list)) and result:
        data = bytes(result[0] or b"")
    elif isinstance(result, dict):
        data = bytes(result.get("data") or b"")
    else:
        return None
    if not data or len(data) > _IMAGE_MAX_BYTES:
        return None
    if data.startswith(b"\xff\xd8\xff"):
        return data, "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return data, "png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return data, "webp"
    return None


def _grid_dir_for_write(home, existing: Path | None) -> Path | None:
    if existing is not None:
        parent = existing.parent
        if parent.is_dir() and not parent.is_symlink():
            return parent
    root_home = _steam_home(home)
    root = root_home / ".local" / "share" / "Steam" / "userdata"
    found: list[Path] = []
    try:
        if not root.is_dir():
            return None
        for user in root.iterdir():
            grid = user / "config" / "grid"
            if grid.is_dir() and not grid.is_symlink():
                found.append(grid)
    except OSError:
        return None
    if not found:
        return None
    found.sort(key=lambda path: path.stat().st_mtime_ns, reverse=True)
    return found[0]


def _proxied_cover(url: str, title: str, title_en: str, platform: str, appid: int) -> str:
    params = [f"url={quote(url, safe='')}"]
    if title:
        params.append("title=" + quote(title, safe=""))
    if title_en:
        params.append("title_en=" + quote(title_en, safe=""))
    if platform:
        params.append("platform=" + quote(platform, safe=""))
    if appid:
        params.append(f"appid={appid}")
    return "http://127.0.0.1:20065/proxy/cover?" + "&".join(params)


def _atomic_bytes(path: Path, data: bytes) -> None:
    fd, temporary = tempfile.mkstemp(dir=str(path.parent), prefix=".grid-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _read_bundled_switch_index() -> list[list[str]]:
    path = Path(__file__).resolve().parents[1] / "defaults" / "switch_cover_index.json.gz"
    if not path.is_file():
        return []
    try:
        payload = json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))
    except (OSError, ValueError):
        return []
    rows = payload.get("entries") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return []
    return [list(item) for item in rows if isinstance(item, list) and len(item) >= 2]


def _read_index(path: Path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _index_fresh(payload: dict) -> bool:
    try:
        fetched = float(payload.get("fetched_at") or 0)
    except (TypeError, ValueError):
        return False
    return time.time() - fetched < _INDEX_TTL


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)

