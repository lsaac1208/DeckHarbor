"""Offline coverage for cloud download planning and catalog entries without file_name."""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py_modules"))

from cloud.errors import DirectLinkError, DirectLinkRateLimited, LoginExpiredError, ShareAccessDeniedError, ShareNotFoundError
from cloud.models import CloudCredential, CloudProviderId, ShareFile, ShareInfo
from cloud.session import SessionManager, SessionStore
from cloud.tianyi.resolver import parse_share_url
from cloud_download import detect_provider_id, format_cloud_error, resolve_cloud_download_plan
from install_pipeline import is_archive, match_files, match_folder, needs_extraction


def file(name, path="", *, directory=False):
    return ShareFile(path or name, name, 0 if directory else 42, directory, path)


def folder(name):
    return file(name, directory=True)


class MatchingTests(unittest.TestCase):
    def test_title_and_openpath_hints(self):
        files = [file("说明.txt"), file("ws2.zip"), file("补丁.7z")]
        self.assertEqual(match_files("", files, "pc", r"ws2\Launcher.exe"), [files[1]])
        self.assertEqual(match_files("巫师2：刺客之王/The Witcher 2", files[:2], openpath="ws2/Launcher.exe"),
                         [files[1]])
        files = [file("补丁.zip"), file("Fatal Fury.rar")]
        self.assertEqual(match_files("", files, openpath="CotW v1.7.1/FATAL FURY.exe"), [files[1]])
        dirs = [folder("Other"), folder("ws2")]
        self.assertIs(match_folder("", dirs, "ws2/Launcher.exe"), dirs[1])

    def test_title_segments_chinese_and_short_tokens(self):
        for title, name in [
            ("巫师2：刺客之王/The Witcher 2", "The Witcher 2.7z"),
            ("黑神话：悟空", "悟空-黑神话.zip"),
            ("II 2K", "2K-II.zip"),
        ]:
            with self.subTest(title=title):
                files = [file("无关.zip"), file(name)]
                self.assertEqual(match_files(title, files), files[1:])

    def test_split_zip_main_first_and_unrelated_documents(self):
        parts = [file("abc.zip"), file("abc.z02"), file("abc.z01")]
        files = parts + [file("游戏.docx"), file("说明.TXT")]
        self.assertEqual(match_files("游戏", files), parts)
        self.assertEqual(match_files("abc.zip", files + [file("补丁.7z")]), parts)
        self.assertEqual(match_files("other", [file("x.7z"), file("other.pdf")]), [file("x.7z")])

    def test_rom_md_is_not_discarded(self):
        files = [file("game.md"), file("other.zip")]
        self.assertEqual(match_files("game.md", files, "genesis"), files[:1])

    def test_tianyi_urls(self):
        for url in [
            "https://h5.cloud.189.cn/#/t/A-b_12?pwd=abc1",
            "https://h5.cloud.189.cn/t/A-b_12?accessCode=abc1",
            "https://share.cloud.189.cn/t/A-b_12?password=abc1",
            "https://cloud.189.cn/web/share?code=A-b_12&pwd=abc1",
            "https://h5.cloud.189.cn/#/share?code=A-b_12&pwd=abc1",
        ]:
            with self.subTest(url=url):
                self.assertEqual(parse_share_url(url), ("A-b_12", "abc1"))
                self.assertEqual(detect_provider_id(url), CloudProviderId.TIANYI)
        self.assertEqual(parse_share_url("https://h5.cloud.189.cn/#t/A-b_12?pwd=abc1"), ("A-b_12", "abc1"))
        self.assertEqual(parse_share_url("https://cloud.189.cn/t/A-b_12（提取码：abc1）"), ("A-b_12", "abc1"))
        self.assertEqual(parse_share_url("https://h5.cloud.189.cn/?pwd=real#/t/A-b_12?pwd="), ("A-b_12", "real"))
        self.assertEqual(parse_share_url("https://h5.cloud.189.cn/?accessCode=real#t/A-b_12?pwd=fake"), ("A-b_12", "real"))
        self.assertEqual(parse_share_url("https://cloud.189.cn/web/share?code=REAL#t/FAKE"), ("REAL", ""))
        for url in (
            "https://pan.baidu.com.example.org/s/123",
            "https://example.org/?code=abcd",
            "javascript:cloud.189.cn/t/A-b_12",
            "ftp://cloud.189.cn/t/A-b_12",
            "/t/A-b_12",
        ):
            with self.assertRaises(ValueError):
                detect_provider_id(url)
            self.assertEqual(parse_share_url(url), ("", ""))

    def test_user_facing_errors(self):
        class ShareExpiredError(Exception):
            pass

        for exc in (ShareExpiredError(), RuntimeError("ShareExpiredError"), RuntimeError("share has expired"),
                    ShareNotFoundError("gone")):
            self.assertIn("分享链接已失效", format_cloud_error(exc))
        self.assertIn("天翼云盘", format_cloud_error(LoginExpiredError("expired"), CloudProviderId.TIANYI))
        self.assertIn("百度网盘", format_cloud_error(LoginExpiredError("baidu 无已保存的凭证")))
        self.assertIn("提取码", format_cloud_error(ShareAccessDeniedError("denied")))
        self.assertIn("频繁", format_cloud_error(DirectLinkRateLimited("429")))


class PlanTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.info = ShareInfo(CloudProviderId.TIANYI, "abcd", "sid", "1234", "title", [])
        self.tianyi = SimpleNamespace(resolve_share=AsyncMock(return_value=self.info), list_share_files=AsyncMock())
        self.baidu = SimpleNamespace(resolve_share=AsyncMock(return_value=self.info))
        self.credential = CloudCredential(CloudProviderId.TIANYI, "fake")
        self.session = SimpleNamespace(ensure_valid=AsyncMock(return_value=self.credential))

    async def plan(self, files, url="https://cloud.189.cn/t/abcd", **kwargs):
        self.info.files = files
        return await resolve_cloud_download_plan(
            share_url=url, session_mgr=self.session, tianyi_provider=self.tianyi,
            baidu_provider=self.baidu, **kwargs,
        )

    async def test_folder_only_pc_share_with_loose_files(self):
        self.tianyi.list_share_files.side_effect = [
            [file("Launcher.exe"), folder("data"), file("readme.txt")],
            [file("strings.bin"), file("asset.dat", "data/texture/asset.dat")],
        ]
        plan = await self.plan([folder("other"), folder("ws2")], game_title="巫师2", openpath="ws2/Launcher.exe")
        self.assertEqual(self.tianyi.list_share_files.await_args_list[0].kwargs["folder_id"], "ws2")
        self.assertEqual({f.name: f.rel_dir for f in plan.files}, {
            "Launcher.exe": "", "readme.txt": "", "strings.bin": "data", "asset.dat": "data/texture",
        })

    async def test_auto_expanded_loose_files_preserve_paths(self):
        plan = await self.plan([file("game.exe"), file("a.dll", "/bin/a.dll"), file("a.dll", r"lib\a.dll")])
        self.assertEqual([f.rel_dir for f in plan.files], ["", "bin", "lib"])

    async def test_loose_game_keeps_data_outside_executable_folder(self):
        plan = await self.plan([file("game.exe", "bin/game.exe"), file("asset.dat", "data/asset.dat")],
                               openpath="bin/game.exe")
        self.assertEqual([f.rel_dir for f in plan.files], ["bin", "data"])

    async def test_auto_expanded_sibling_games_are_not_merged(self):
        files = [file("Launcher.exe", "other/Launcher.exe"), file("Launcher.exe", "ws2/Launcher.exe"),
                 file("data.dat", "ws2/bin/data.dat")]
        plan = await self.plan(files, openpath="ws2/Launcher.exe")
        self.assertEqual([f.file_id for f in plan.files], ["ws2/Launcher.exe", "ws2/bin/data.dat"])
        with self.assertRaisesRegex(LookupError, "多个游戏目录"):
            await self.plan(files, game_title="unknown")

    async def test_folder_archive_uses_openpath_and_split_family(self):
        parts = [file("ws2.7z.001"), file("ws2.7z.002")]
        self.tianyi.list_share_files.return_value = [file("说明.txt"), file("patch.zip")] + parts
        plan = await self.plan([folder("Games")], openpath="ws2/Launcher.exe", game_title="巫师2")
        self.assertEqual([f.name for f in plan.files], [p.name for p in parts])
        self.assertEqual((plan.share_id, plan.resolved_title, plan.archive_password), ("sid", "title", "1234"))

    async def test_diagnostics_and_path_validation(self):
        with self.assertRaisesRegex(LookupError, "巫师2.*other.zip"):
            await self.plan([file("other.zip"), file("patch.zip")], game_title="巫师2")
        for unsafe in (file("../game.zip"), file("game.exe", r"game\..\game.exe")):
            with self.assertRaisesRegex(LookupError, "不安全"):
                await self.plan([unsafe])

    async def test_directory_limits_are_enforced(self):
        self.tianyi.list_share_files.side_effect = [
            [folder("d2")], [folder("d3")], [folder("d4")], [folder("d5")],
        ]
        with self.assertRaisesRegex(LookupError, "展开限制"):
            await self.plan([folder("game")])
        self.assertEqual(self.tianyi.list_share_files.await_count, 4)
        self.tianyi.list_share_files.reset_mock()
        self.tianyi.list_share_files.side_effect = [[folder(str(i)) for i in range(42)]] + [[]] * 40
        with self.assertRaisesRegex(LookupError, "展开限制"):
            await self.plan([folder("game")])
        self.assertLessEqual(self.tianyi.list_share_files.await_count, 40)

    def test_single_digit_and_folder_scoring_improvements(self):
        ds_files = [file("Dark Souls 3.zip"), file("Dark Souls 2.zip")]
        self.assertEqual(match_files("Dark Souls 2", ds_files), [ds_files[1]])

        # 1-segment openpath should not override title match on folders, and exact folder beats greedy weak substring
        dirs = [folder("News2"), folder("Launcher"), folder("The Witcher 2")]
        self.assertIs(match_folder("The Witcher 2", dirs, "Launcher.exe"), dirs[2])

    async def test_nested_same_name_root_doc_and_embedded_zip(self):
        # Nested folder sharing same name as parent preserves nested folder segment
        self.tianyi.list_share_files.side_effect = [
            [file("Witcher2", "Witcher2/Witcher2", directory=True)],
            [file("game.exe", "Witcher2/Witcher2/bin/game.exe")],
        ]
        plan = await self.plan([folder("Witcher2")], game_title="Witcher2")
        self.assertEqual(plan.files[0].rel_dir, "Witcher2/bin")

        # Root 说明.txt does not merge sibling game folders; unpacked .exe keeps embedded Mod/extra.zip
        multi = [
            file("说明.txt", "说明.txt"),
            file("GameA.exe", "GameA/GameA.exe"),
            file("GameB.exe", "GameB/GameB.exe"),
            file("extra.zip", "GameB/Mod/extra.zip"),
        ]
        plan2 = await self.plan(multi, game_title="GameB")
        self.assertEqual({f.name for f in plan2.files}, {"GameB.exe", "extra.zip"})

        # DirectLinkError preserves descriptive message
        from cloud.errors import DirectLinkError
        self.assertEqual(format_cloud_error(DirectLinkError("文件体积过大需要客户端")), "文件体积过大需要客户端")

        # Numeric split volumes >= .004 are recognized while version decimals like .1 are not
        self.assertTrue(is_archive("game.004"))
        self.assertTrue(needs_extraction("game.005", "pc"))
        self.assertFalse(is_archive("CotW v1.7.1"))

        # Root 说明.txt alongside unexpanded game folders still triggers folder expansion
        self.tianyi.list_share_files.reset_mock()
        self.tianyi.list_share_files.side_effect = [[file("GameA.zip")]]
        plan_doc_dir = await self.plan([file("说明.txt"), folder("GameA"), folder("GameB")], game_title="GameA")
        self.assertEqual(self.tianyi.list_share_files.await_count, 1)
        self.assertEqual([f.name for f in plan_doc_dir.files], ["GameA.zip"])

        # Sibling Game.exe + data.zip keeps whole unpacked game together even when title matches data.zip
        plan_sib = await self.plan([file("Game.exe"), file("data.zip")], game_title="Game Data", file_name="Game.exe", openpath="Game.exe")
        self.assertEqual({f.name for f in plan_sib.files}, {"Game.exe", "data.zip"})

    async def test_ps3_only_expands_selected_folder_and_sorts(self):
        self.tianyi.list_share_files.return_value = [file("game.part2.rar"), file("game.part1.rar")]
        plan = await self.plan([folder("CH001"), folder("CH002")], file_name="CH002", platform="ps3")
        self.tianyi.list_share_files.assert_awaited_once_with(
            "sid", self.credential, folder_id="CH002", share_code="abcd", access_code="1234")
        self.assertEqual([f.name for f in plan.files], ["game.part1.rar", "game.part2.rar"])

    async def test_baidu_routing_and_missing_auth(self):
        url = "https://pan.baidu.com/s/1abcde"
        self.info.provider = self.credential.provider = CloudProviderId.BAIDU
        plan = await self.plan([file("game.rar")], url, access_code="1234")
        self.assertEqual(plan.provider_id, CloudProviderId.BAIDU)
        self.session.ensure_valid.assert_awaited_once_with(self.baidu)
        self.baidu.resolve_share.assert_awaited_once_with(url, self.credential, access_code="1234")
        self.tianyi.resolve_share.assert_not_awaited()
        self.session.ensure_valid.side_effect = LoginExpiredError("baidu 无已保存的凭证")
        with self.assertRaisesRegex(LoginExpiredError, "百度网盘.*授权"):
            await self.plan([], url)
        self.baidu.resolve_share.assert_awaited_once()

    def test_new_provider_url_routing_and_error_formatting(self):
        for url, expected in [
            ("https://pan.quark.cn/s/qKey?pwd=ab12", CloudProviderId.QUARK),
            ("https://www.123pan.com/s/abc.html 提取码: 1234", CloudProviderId.PAN123),
            ("https://123865.com/s/xyz", CloudProviderId.PAN123),
            ("https://www.123865.com/s/xyz", CloudProviderId.PAN123),
            ("https://www.123912.com/s/xyz", CloudProviderId.PAN123),
            ("https://url12.ctfile.com/f/11-22-a", CloudProviderId.CTFILE),
            ("https://t00y.com/d/dir123", CloudProviderId.CTFILE),
            ("https://files.example.org/releases/Witcher2.zip?sign=1", CloudProviderId.DIRECT),
            ("https://cdn.example.org/roms/Mario.nsp", CloudProviderId.DIRECT),
            ("https://list.example.org/d/Games/Nested", CloudProviderId.DIRECT),
        ]:
            with self.subTest(url=url):
                self.assertEqual(detect_provider_id(url), expected)

        self.assertEqual(
            detect_provider_id("https://list.example.org/s/private", alist_url="https://list.example.org"),
            CloudProviderId.DIRECT,
        )

        for bad in (
            "https://pan.quark.cn.example.org/s/qKey",
            "https://123pan.com.evil.org/s/pKey",
            "https://ctfile.com.example.org/f/11-22-a",
            "https://pan.baidu.com.example.org/d/Game.zip",
            "https://github.com/org/repo/blob/main/README.md",
            "https://files.example.org/a.zip\r\nInject: 1",
            "http://user:pass@files.example.org/a.zip",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    detect_provider_id(bad)

        self.assertIn("夸克", format_cloud_error(LoginExpiredError("expired"), CloudProviderId.QUARK))
        self.assertIn("OpenList", format_cloud_error(LoginExpiredError("expired"), CloudProviderId.DIRECT))
        captcha = "需要人机验证，请在官方网页完成验证后重试"
        self.assertEqual(format_cloud_error(ShareAccessDeniedError(captcha), CloudProviderId.PAN123), captcha)
        self.assertEqual(format_cloud_error(DirectLinkError(captcha), CloudProviderId.CTFILE), captcha)

    async def test_off_origin_direct_url_does_not_probe_offline_alist_or_leak_token(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(f"{tmp}/credentials.json")
            store.save(CloudCredential(
                provider=CloudProviderId.DIRECT,
                cookie="",
                access_token="alist-secret-token",
                raw_extra={"alist_url": "http://127.0.0.1:1/alist"},
            ))
            mgr = SessionManager(store)

            # External HTTP archive must neither probe unreachable AList nor carry AList token
            direct_ext = SimpleNamespace(
                provider_id=CloudProviderId.DIRECT,
                requires_auth=False,
                check_login=AsyncMock(side_effect=AssertionError("should not probe offline AList for off-origin URL")),
                resolve_share=AsyncMock(return_value=ShareInfo(
                    CloudProviderId.DIRECT, "https://cdn.example.org/Game.zip",
                    "https://cdn.example.org/Game.zip", "", "Game.zip",
                    [ShareFile("https://cdn.example.org/Game.zip", "Game.zip", 1024, False)],
                )),
                list_share_files=AsyncMock(),
            )
            plan = await resolve_cloud_download_plan(
                share_url="https://cdn.example.org/Game.zip",
                file_name="Game.zip",
                session_mgr=mgr,
                providers={CloudProviderId.DIRECT: direct_ext},
            )
            passed_cred = direct_ext.resolve_share.await_args.args[1]
            self.assertEqual(passed_cred.access_token, "")
            self.assertEqual(passed_cred.raw_extra, {})
            self.assertEqual(plan.files[0].name, "Game.zip")

            # Matching configured AList URL receives saved token and raw_extra
            direct_alist = SimpleNamespace(
                provider_id=CloudProviderId.DIRECT,
                requires_auth=False,
                check_login=AsyncMock(),
                resolve_share=AsyncMock(return_value=ShareInfo(
                    CloudProviderId.DIRECT, "/Games/Game.7z", "/Games/Game.7z", "", "Game.7z",
                    [ShareFile("/Games/Game.7z", "Game.7z", 2048, False)],
                )),
                list_share_files=AsyncMock(),
            )
            await resolve_cloud_download_plan(
                share_url="http://127.0.0.1:1/alist/Games/Game.7z",
                file_name="Game.7z",
                session_mgr=mgr,
                providers={CloudProviderId.DIRECT: direct_alist},
            )
            alist_cred = direct_alist.resolve_share.await_args.args[1]
            self.assertEqual(alist_cred.access_token, "alist-secret-token")
            self.assertEqual(alist_cred.raw_extra.get("alist_url"), "http://127.0.0.1:1/alist")

            # Token-only record without alist_url must never forward stored token to any host
            store.save(CloudCredential(CloudProviderId.DIRECT, "", access_token="orphan-secret", raw_extra={}))
            direct_ext.resolve_share.reset_mock()
            await resolve_cloud_download_plan(
                share_url="https://cdn.example.org/api/fs/get?path=/Game.zip",
                file_name="Game.zip",
                session_mgr=mgr,
                providers={CloudProviderId.DIRECT: direct_ext},
            )
            self.assertEqual(direct_ext.resolve_share.await_args.args[1].access_token, "")

    async def test_mixed_root_exe_and_data_directory_expands_subdirs(self):
        self.info.files = [file("Game.exe"), folder("Data")]
        self.tianyi.list_share_files.side_effect = [
            [file("asset.dat", "Data/asset.dat")],
        ]
        plan = await resolve_cloud_download_plan(
            share_url="https://cloud.189.cn/t/mixed",
            game_title="MixedGame",
            openpath="Game.exe",
            session_mgr=self.session,
            tianyi_provider=self.tianyi,
            baidu_provider=self.baidu,
        )
        self.assertEqual({(f.name, f.rel_dir) for f in plan.files}, {
            ("Game.exe", ""),
            ("asset.dat", "Data"),
        })
