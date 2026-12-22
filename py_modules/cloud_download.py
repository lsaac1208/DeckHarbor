"""解析云盘分享并选择下载目标，不获取直链或写入本地文件。"""

from __future__ import annotations

import os
import posixpath
import re
from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import unquote, urlsplit

from cloud import get_provider
from cloud.direct.provider import clean_url
from cloud.errors import (
    CloudError, DirectLinkError, DirectLinkExpiredError, DirectLinkRateLimited, LoginExpiredError,
    ShareAccessDeniedError, ShareNotFoundError,
)
from cloud.models import CloudCredential, CloudProviderId, ShareFile
from install_pipeline import (
    ROM_EXTENSIONS, _DOCUMENT_EXTENSIONS, _openpath_hints, _split_archive_base,
    classify_game, is_archive, match_files, match_folder, normalize_platform,
)


@dataclass
class CloudFileTarget:
    file_id: str
    name: str
    size_bytes: int
    rel_dir: str = ""
    remote_revision: str = ""


@dataclass
class CloudDownloadPlan:
    provider_id: CloudProviderId
    share_id: str
    share_url: str
    access_code: str
    archive_password: str
    files: list[CloudFileTarget]
    resolved_title: str = ""


_HOST_PROVIDER_EXACT: dict[str, CloudProviderId] = {
    "pan.baidu.com": CloudProviderId.BAIDU,
    "yun.baidu.com": CloudProviderId.BAIDU,
    "cloud.189.cn": CloudProviderId.TIANYI,
    "share.cloud.189.cn": CloudProviderId.TIANYI,
    "h5.cloud.189.cn": CloudProviderId.TIANYI,
    "m.cloud.189.cn": CloudProviderId.TIANYI,
    "pan.quark.cn": CloudProviderId.QUARK,
    "123pan.com": CloudProviderId.PAN123,
    "www.123pan.com": CloudProviderId.PAN123,
    "123pan.cn": CloudProviderId.PAN123,
    "www.123pan.cn": CloudProviderId.PAN123,
    "123684.com": CloudProviderId.PAN123,
    "www.123684.com": CloudProviderId.PAN123,
    "123865.com": CloudProviderId.PAN123,
    "www.123865.com": CloudProviderId.PAN123,
    "123912.com": CloudProviderId.PAN123,
    "www.123912.com": CloudProviderId.PAN123,
}
_CTFILE_SUFFIXES = ("ctfile.com", "ctfile.net", "t00y.com")
_SPOOF_DOMAINS = tuple(_HOST_PROVIDER_EXACT.keys()) + _CTFILE_SUFFIXES
_ALL_ROM_EXTENSIONS = frozenset().union(*ROM_EXTENSIONS.values())
_DIRECT_EXTRA_EXTENSIONS = (
    ".tar.gz", ".tar.xz", ".tar.bz2", ".tar.zst", ".tgz",
    ".exe", ".msi", ".appimage", ".dmg", ".deb", ".apk", ".vpk", ".wbfs", ".rvz", ".gcz",
)
_IGNORED_DIRECT_NAMES = {"readme.md", "index.html", "index.htm", "index.php"}
_OPENLIST_API_PATHS = ("/api/fs/list", "/api/fs/get", "/api/public/settings")
_PROVIDER_TEXT_HINTS: tuple[tuple[tuple[str, ...], CloudProviderId], ...] = (
    (("baidu", "百度"), CloudProviderId.BAIDU),
    (("quark", "夸克"), CloudProviderId.QUARK),
    (("123pan", "123云盘"), CloudProviderId.PAN123),
    (("ctfile", "城通"), CloudProviderId.CTFILE),
    (("openlist", "alist", "直链服务"), CloudProviderId.DIRECT),
    (("tianyi", "天翼"), CloudProviderId.TIANYI),
)
_AUTH_ERROR_MESSAGES: dict[CloudProviderId, str] = {
    CloudProviderId.BAIDU: "百度网盘未授权或登录已过期，请在设置中重新授权百度网盘",
    CloudProviderId.QUARK: "夸克网盘 Cookie 未配置或已过期，请在设置中保存有效夸克 Cookie",
    CloudProviderId.DIRECT: "OpenList / AList 认证失败，请在设置中检查服务地址和 Token",
    CloudProviderId.PAN123: "123云盘认证失败或登录已过期，请检查或清除 Token 后重试",
    CloudProviderId.CTFILE: "城通网盘访问被拒绝，请确认分享链接或稍后重试",
    CloudProviderId.TIANYI: "天翼云盘未登录或登录已过期，请在设置中重新登录天翼云盘",
}
_UNSET = object()


def is_alist_url_match(target_url: str, alist_url: str) -> bool:
    """判断目标 URL 是否位于已配置的 OpenList / AList 服务基址下。"""
    base = clean_url(alist_url)
    target = clean_url(target_url)
    if not base or not target:
        return False
    bp = urlsplit(base)
    tp = urlsplit(target)
    if bp.scheme.lower() != tp.scheme.lower() or bp.netloc.lower() != tp.netloc.lower():
        return False
    base_path = (bp.path or "").rstrip("/")
    target_path = tp.path or "/"
    return (not base_path) or target_path == base_path or target_path.startswith(base_path + "/")


def _parse_candidate_url(raw_url: str):
    raw = str(raw_url or "").strip()
    if not raw or raw.startswith("//"):
        return None, False
    has_scheme = "://" in raw
    if not has_scheme and ":" in raw.split("/", 1)[0]:
        scheme_part, rest = raw.split(":", 1)
        if scheme_part.isalpha() and not (rest and rest[0].isdigit()):
            return None, False
    candidate = raw if has_scheme else "//" + raw
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return None, False
    if has_scheme and parsed.scheme.lower() not in ("http", "https"):
        return None, False
    if not parsed.hostname:
        return None, False
    return parsed, has_scheme


def detect_provider_id(share_url: str, *, alist_url: str = "") -> CloudProviderId:
    url = str(share_url or "").strip()
    if any(c in url for c in ("\r", "\n", "\x00", "\t")):
        raise ValueError("分享链接包含非法控制字符")
    parsed, has_scheme = _parse_candidate_url(url)
    if parsed:
        host = (parsed.hostname or "").lower()
        provider = _HOST_PROVIDER_EXACT.get(host)
        if provider is not None:
            return provider
        if host in _CTFILE_SUFFIXES or any(host.endswith("." + suffix) for suffix in _CTFILE_SUFFIXES):
            return CloudProviderId.CTFILE
        if any((d + ".") in host or host.endswith("." + d) for d in _SPOOF_DOMAINS):
            raise ValueError("不支持的分享链接，请使用天翼/百度/夸克/123/城通网盘或 HTTP/OpenList 直链")

        if has_scheme:
            head = re.split(r"(?:[\s，,（【]+)(?=提取码|密码)", url, maxsplit=1)[0]
            cleaned = clean_url(head)
            if cleaned:
                if alist_url and is_alist_url_match(cleaned, alist_url):
                    return CloudProviderId.DIRECT
                dp = urlsplit(cleaned)
                raw_path = unquote(dp.path or "")
                path_lower = raw_path.lower()
                if any(path_lower == api or path_lower.endswith(api) for api in _OPENLIST_API_PATHS):
                    return CloudProviderId.DIRECT
                if re.match(r"^/d/.+", path_lower):
                    return CloudProviderId.DIRECT
                base = posixpath.basename(raw_path.rstrip("/"))
                lower_base = base.lower()
                if lower_base and lower_base not in _IGNORED_DIRECT_NAMES:
                    _, ext = os.path.splitext(lower_base)
                    if (
                        is_archive(base)
                        or _split_archive_base(base)
                        or ext in _ALL_ROM_EXTENSIONS
                        or any(lower_base.endswith(e) for e in _DIRECT_EXTRA_EXTENSIONS)
                    ):
                        return CloudProviderId.DIRECT
    raise ValueError("不支持的分享链接，请使用天翼/百度/夸克/123/城通网盘或 HTTP/OpenList 直链")


def _infer_error_provider(text: str, provider_id: CloudProviderId | None) -> CloudProviderId:
    if provider_id is not None:
        return provider_id
    for hints, pid in _PROVIDER_TEXT_HINTS:
        if any(h in text for h in hints):
            return pid
    return CloudProviderId.TIANYI


def format_cloud_error(exc: Exception, provider_id: CloudProviderId | None = None) -> str:
    message = str(exc).strip()
    text = f"{type(exc).__name__} {message}".lower()
    has_zh = bool(re.search(r"[\u4e00-\u9fff]", message))
    inferred_provider = _infer_error_provider(text, provider_id)
    if (
        isinstance(exc, DirectLinkRateLimited) or getattr(exc, "status", None) == 429
        or re.search(r"\b429\b", text)
        or any(s in text for s in ("rate limit", "too many requests", "频繁", "限流"))
    ):
        return "云盘请求过于频繁，请稍后重试"
    if any(s in text for s in ("captcha", "验证码", "人机验证", "滑块验证", "官方网页完成验证")):
        return message if has_zh else "需要完成人机验证，请在官方网页完成验证后重试"
    if isinstance(exc, ShareNotFoundError) or any(
        s in text for s in ("shareexpirederror", "share has expired", "sharenotfounderror", "分享已过期", "分享已失效")
    ):
        return "分享链接已失效、已过期或不存在，请更换分享链接"
    if isinstance(exc, ShareAccessDeniedError) or any(
        s in text for s in ("提取码", "access code", "accesscodeerror")
    ):
        if has_zh and not any(s in text for s in ("提取码", "密码", "denied", "access code")):
            return message
        return "分享提取码错误或缺失，请核对提取码和访问权限"
    if isinstance(exc, LoginExpiredError) or any(
        s in text for s in ("登录已过期", "未登录", "未授权", "invalid_token", "access token expired")
    ):
        return _AUTH_ERROR_MESSAGES.get(inferred_provider, _AUTH_ERROR_MESSAGES[CloudProviderId.TIANYI])
    if isinstance(exc, DirectLinkExpiredError):
        return message if has_zh else "云盘直链已过期，请重试继续下载"
    return message if isinstance(exc, (LookupError, ValueError, CloudError, RuntimeError, OSError)) and message else "云盘请求失败，请稍后重试"


def _path_parts(path: str) -> list[str]:
    # 云盘可能返回以 / 开头的远端路径。只使用经过校验的相对分量。
    raw_parts = [p for p in re.split(r"[/\\]+", path or "") if p != "" and p != "."]
    if any(
        not p.strip()
        or p == ".."
        or (len(p) >= 2 and p[1] == ":")
        or any(ord(c) < 32 for c in p)
        for p in raw_parts
    ):
        raise LookupError("分享中含有不安全的文件路径")
    return raw_parts


def _entry_path(entry: ShareFile) -> list[str]:
    if _path_parts(entry.name) != [entry.name]:
        raise LookupError("分享中含有不安全的文件名")
    parts = _path_parts(getattr(entry, "path", ""))
    if not parts or parts[-1] != entry.name:
        parts.append(entry.name)
    return parts


def _choose_folder(dirs, openpath, file_name, game_title, *, required=True):
    if len(dirs) == 1:
        return dirs[0]
    dir_hint, _ = _openpath_hints(openpath)
    target = "/".join(h for h in (dir_hint, file_name, game_title) if h)
    folder = match_folder(target, dirs)
    if folder:
        return folder
    if not required:
        return None
    names = "、".join(d.name[:40] for d in dirs[:5])
    raise LookupError(f"未找到匹配文件夹（目标：{file_name or game_title or openpath}，可用：{names}）")


async def _expand_folder(folder, list_children, *, root_prefix=None, visited=None) -> list[ShareFile]:
    """按需展开选中目录。兼容已递归展开的路径以及只返回子项名称的接口。"""
    pending = [(folder, list(root_prefix or []), 1)]
    if visited is None:
        visited = set()
    seen_files = set()
    files = []
    while pending:
        current, parent, depth = pending.pop()
        if current.file_id in visited:
            continue
        if depth > 4 or len(visited) >= 40:
            raise LookupError("分享目录超过展开限制（最多 4 层、40 个目录），请使用更具体的分享链接")
        visited.add(current.file_id)
        prefix = _entry_path(current)
        for child in await list_children(current):
            parts = _entry_path(child)
            if len(parts) > len(prefix) and parts[:len(prefix)] == prefix:
                parts = parts[len(prefix):]
            elif len(parts) > 1 and parts[0] == current.name:
                parts = parts[1:]
            path = parent + parts
            if child.is_directory:
                pending.append((child, path, depth + 1))
            else:
                rel_key = (child.file_id, "/".join(path))
                if rel_key in seen_files:
                    continue
                seen_files.add(rel_key)
                files.append(ShareFile(child.file_id, child.name, child.size_bytes, False, "/".join(path)))
    return files


def _scope_expanded_files(files, openpath, file_name, game_title):
    """天翼可能已将多个游戏目录展开到同一列表，优先限定到目标目录。"""
    groups = {}
    for f in files:
        parts = _entry_path(f)
        if len(parts) == 1:
            ext = os.path.splitext(f.name)[1].lower()
            if ext in _DOCUMENT_EXTENSIONS:
                continue
            return files
        groups.setdefault(parts[0], []).append(f)
    if not groups:
        return files
    # 同一游戏的 bin/ 和 data/ 也可能并列，不能只留下启动文件的目录。
    game_dirs = [
        name for name, group in groups.items()
        if any(f.name.lower().endswith(".exe") or is_archive(f.name) for f in group)
    ]
    if len(game_dirs) < 2:
        return files
    dirs = [ShareFile(name, name, 0, True) for name in game_dirs]
    folder = _choose_folder(dirs, openpath, file_name, game_title, required=False)
    if folder:
        return groups[folder.name]
    if sum(any(f.name.lower().endswith(".exe") for f in group) for group in groups.values()) > 1:
        raise LookupError(f"分享内有多个游戏目录，未找到匹配文件夹（目标：{file_name or game_title or openpath}）")
    return files


def _select_files(files, file_name, game_title, platform, openpath, *, unpacked=False):
    if not files:
        raise LookupError("分享内没有可下载文件")
    if not platform:
        if not unpacked:
            files = _scope_expanded_files(files, openpath, file_name, game_title)
        non_docs = [f for f in files if os.path.splitext(f.name)[1].lower() not in _DOCUMENT_EXTENSIONS] or files
        exes = [f for f in non_docs if f.name.lower().endswith(".exe")]
        archives = [f for f in files if is_archive(f.name) or _split_archive_base(f.name)]
        game_assets = [f for f in non_docs if not is_archive(f.name) and not _split_archive_base(f.name)]
        _, exe_stem = _openpath_hints(openpath)
        exe_stems = {os.path.splitext(e.name)[0].lower() for e in exes}
        exe_names = {e.name.lower() for e in exes}
        explicit_exe_target = (
            (exe_stem and exe_stem.lower() in exe_stems)
            or (
                file_name
                and (
                    str(file_name).strip().lower() in exe_names
                    or os.path.splitext(str(file_name).strip().lower())[0] in exe_stems
                )
            )
        )
        if exes and (
            explicit_exe_target
            or not archives
            or len(game_assets) > len(exes)
            or any(len(_entry_path(a)) > 1 for a in archives)
            or (len(archives) == 1 and not any(
                match_files(hint, [archives[0]] + exes) == [archives[0]]
                for hint in (file_name, game_title) if hint
            ))
        ):
            return [CloudFileTarget(f.file_id, f.name, f.size_bytes, "/".join(_entry_path(f)[:-1]), getattr(f, "remote_revision", "")) for f in files]
        if archives:
            files = archives
        elif unpacked or any(f.name.lower().endswith(".exe") or len(_entry_path(f)) > 1 for f in files):
            return [CloudFileTarget(f.file_id, f.name, f.size_bytes, "/".join(_entry_path(f)[:-1]), getattr(f, "remote_revision", "")) for f in files]

    # match_files 将分卷和主文件归为一组，用启动目录和 exe 名匹配整组。
    matched = match_files(file_name or game_title, files, platform, openpath=openpath)
    if not matched and file_name and game_title and not platform:
        matched = match_files(game_title, files, openpath=openpath)
    if not matched:
        names = "、".join(f.name[:40] for f in files[:5])
        raise LookupError(f"未找到匹配文件（目标：{file_name or game_title or openpath}，可用：{names}）")
    return [CloudFileTarget(f.file_id, f.name, f.size_bytes, remote_revision=getattr(f, "remote_revision", "")) for f in matched]


def _resolve_provider(
    provider_id: CloudProviderId,
    *,
    providers: Mapping[Any, Any] | None = None,
    tianyi_provider: Any = _UNSET,
    baidu_provider: Any = _UNSET,
):
    if providers:
        prov = providers.get(provider_id) or providers.get(provider_id.value)
        if prov is not None:
            return prov
    if provider_id == CloudProviderId.TIANYI and tianyi_provider is not _UNSET:
        return tianyi_provider
    if provider_id == CloudProviderId.BAIDU and baidu_provider is not _UNSET:
        return baidu_provider
    try:
        return get_provider(provider_id)
    except ValueError:
        return None


async def resolve_provider_credential(
    session_mgr: Any,
    provider: Any,
    *,
    share_url: str = "",
) -> CloudCredential:
    """获取指定网盘的有效凭证；直链/AList 仅在目标匹配已配 AList 时携带其凭证。"""
    if provider is None or session_mgr is None:
        raise LoginExpiredError("未登录")
    pid = getattr(provider, "provider_id", None)
    store = getattr(session_mgr, "_store", None)
    if pid == CloudProviderId.DIRECT and store is not None:
        cred = store.load(CloudProviderId.DIRECT)
        if cred is None:
            return CloudCredential(CloudProviderId.DIRECT, "")
        saved_alist = str((cred.raw_extra or {}).get("alist_url", "") or "").strip()
        if not saved_alist or not is_alist_url_match(share_url, saved_alist):
            return CloudCredential(CloudProviderId.DIRECT, "")
        return cred
    cred = await session_mgr.ensure_valid(provider)
    if cred is None:
        raise LoginExpiredError("未登录")
    return cred


def configured_alist_url(session_mgr: Any) -> str:
    store = getattr(session_mgr, "_store", None)
    if store is None:
        return ""
    try:
        cred = store.load(CloudProviderId.DIRECT)
    except Exception:
        return ""
    if not cred:
        return ""
    return str((cred.raw_extra or {}).get("alist_url", "") or "").strip()


async def resolve_cloud_download_plan(
    *, share_url: str, file_name: str = "", game_id: str = "", game_title: str = "",
    platform: str = "", openpath: str = "", access_code: str = "",
    session_mgr, tianyi_provider=_UNSET, baidu_provider=_UNSET,
    providers: Mapping[Any, Any] | None = None,
) -> CloudDownloadPlan:
    share_url = str(share_url or "").strip()
    alist_url = configured_alist_url(session_mgr)
    provider_id = detect_provider_id(share_url, alist_url=alist_url)
    provider = _resolve_provider(
        provider_id,
        providers=providers,
        tianyi_provider=tianyi_provider,
        baidu_provider=baidu_provider,
    )
    try:
        credential = await resolve_provider_credential(session_mgr, provider, share_url=share_url)
    except LoginExpiredError as exc:
        raise LoginExpiredError(format_cloud_error(exc, provider_id)) from exc

    resolved = await provider.resolve_share(share_url, credential, access_code=access_code)
    if not resolved or not resolved.files:
        raise LookupError("分享内没有可下载文件")
    code = getattr(resolved, "access_code", "") or access_code

    async def list_children(folder):
        if not hasattr(provider, "list_share_files"):
            raise LookupError("当前云盘不支持展开分享文件夹")
        return await provider.list_share_files(
            resolved.share_id, credential, folder_id=folder.file_id,
            share_code=getattr(resolved, "share_code", ""), access_code=code,
        )

    platform = normalize_platform(platform)
    rom = classify_game(game_id, platform, file_name) == "emulator_rom"
    dirs = [f for f in resolved.files if f.is_directory]
    files = [f for f in resolved.files if not f.is_directory]
    if rom and platform == "ps3":
        folder = match_folder(file_name, dirs)
        if not folder:
            raise LookupError(f"PS3: 未找到匹配文件夹（目标: {file_name}）")
        prefix = _entry_path(folder)
        selected = [f for f in files if _entry_path(f)[:len(prefix)] == prefix]
        if not selected:
            selected = [f for f in await list_children(folder) if not f.is_directory]
        if not selected:
            raise LookupError(f"PS3: 文件夹 {folder.name} 内没有可下载文件")
        targets = [CloudFileTarget(f.file_id, f.name, f.size_bytes, remote_revision=getattr(f, "remote_revision", ""))
                   for f in sorted(selected, key=lambda f: f.name.lower())]
    else:
        payload_files = [
            f for f in files
            if os.path.splitext(f.name)[1].lower() not in _DOCUMENT_EXTENSIONS
        ]
        folder_only = (not payload_files) and bool(dirs)
        if folder_only:
            folder = _choose_folder(dirs, openpath, file_name, game_title)
            files = await _expand_folder(folder, list_children)
            targets = _select_files(files, file_name, game_title, platform if rom else "",
                                    openpath, unpacked=True)
        elif dirs and not rom:
            has_root_exe = any(f.name.lower().endswith(".exe") for f in payload_files)
            has_root_archive = any(is_archive(f.name) or _split_archive_base(f.name) for f in payload_files)
            if has_root_exe or not has_root_archive:
                shared_visited: set = set()
                expanded = list(files)
                for subdir in dirs:
                    expanded.extend(await _expand_folder(
                        subdir, list_children, root_prefix=_entry_path(subdir), visited=shared_visited,
                    ))
                targets = _select_files(expanded, file_name, game_title, "", openpath, unpacked=False)
            else:
                try:
                    targets = _select_files(files, file_name, game_title, "", openpath, unpacked=False)
                except LookupError:
                    folder = _choose_folder(dirs, openpath, file_name, game_title)
                    sub_files = await _expand_folder(folder, list_children)
                    targets = _select_files(sub_files, file_name, game_title, "", openpath, unpacked=True)
        else:
            targets = _select_files(files, file_name, game_title, platform if rom else "",
                                    openpath, unpacked=False)

    for target in targets:
        if _path_parts(target.name) != [target.name]:
            raise LookupError("分享中含有不安全的文件名")
    return CloudDownloadPlan(
        provider_id=provider_id, share_id=resolved.share_id, share_url=share_url,
        access_code=code, archive_password=access_code or code, files=targets,
        resolved_title=getattr(resolved, "title", "") or "",
    )
