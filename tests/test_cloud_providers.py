"""Offline contract tests. Exercise actual request construction without opening sockets."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, urlsplit
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py_modules"))

from cloud.ctfile import CtfileProvider
from cloud.direct import DirectHttpProvider
from cloud.direct.provider import _Redirect
from cloud.errors import (
    DirectLinkError, DirectLinkExpiredError, DirectLinkRateLimited, LoginExpiredError,
    ShareAccessDeniedError, ShareNotFoundError,
)
from cloud.models import CloudCredential, CloudProviderId, ShareFile
from cloud.pan123 import Pan123Provider
from cloud.quark import QuarkProvider

QUARK = "https://pan.quark.cn/s/qKey"
PAN = "https://www.123pan.com/s/pKey"
CT = "https://url12.ctfile.com/"
BASE = "https://list.example.org"
HTTP = "https://files.example.org/a.zip"


def response(data=None, **headers):
    body = io.BytesIO(json.dumps(data).encode())
    body.headers = headers
    return body


def ok(data):
    return response({"code": 0, "data": data})


def http_error(code, message=""):
    return HTTPError(HTTP, code, "", {}, io.BytesIO(message.encode()))


class Offline(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.http = self.enterContext(patch("cloud.direct.provider._open"))
        self.http.side_effect = AssertionError("unexpected HTTP request")
        self.direct = DirectHttpProvider()
        self.quark = QuarkProvider()
        self.pan = Pan123Provider()
        self.ct = CtfileProvider()
        self.dc = CloudCredential(CloudProviderId.DIRECT, "")
        self.qc = CloudCredential(CloudProviderId.QUARK, "q=test")
        self.pc = CloudCredential(CloudProviderId.PAN123, "")
        self.cc = CloudCredential(CloudProviderId.CTFILE, "")

    def req(self, index=-1):
        return self.http.call_args_list[index].args[0]

    def query(self, index=-1):
        return {k: v[0] for k, v in parse_qs(urlsplit(self.req(index).full_url).query,
                                              keep_blank_values=True).items()}

    def body(self, index=-1):
        return json.loads(self.req(index).data)

    def paths(self):
        return [urlsplit(call.args[0].full_url).path for call in self.http.call_args_list]


class ParsingAndAuth(Offline):
    def test_direct_preserves_signed_query_and_rejects_credentials(self):
        for query, pwd in [("", ""), ("?pwd=xyz", "xyz"), ("?password=abc&sig=a%2Bb", "abc")]:
            self.assertEqual(self.direct.parse_share_url(HTTP + query), (HTTP + query, pwd))
        for bad in ["ftp://a.com/a", "http:///a", "file:///etc", "//h/file", "http://user:pwd@h/f",
                    "https://user@h", "https://a:b/x", "https://h/\r\nX:foo", "https://[bad"]:
            self.assertEqual(self.direct.parse_share_url(bad), ("", ""))

    def test_hosts_paths_and_notes(self):
        self.assertEqual(self.quark.parse_share_url(QUARK + "?pwd=ab12 提取码：0000"), ("qKey", "ab12"))
        self.assertEqual(self.quark.parse_share_url(QUARK + " 提取码：Q12a"), ("qKey", "Q12a"))
        for host in ("123pan.com", "www.123pan.com", "123pan.cn", "www.123pan.cn", "123684.com",
                     "www.123684.com", "123865.com", "www.123865.com", "123912.com", "www.123912.com"):
            url = f"https://{host}/s/a-b_c.html"
            self.assertEqual(self.pan.parse_share_url(url + " 提取码: 1234"), ("a-b_c", "1234"))
            self.assertEqual(self.pan.parse_share_url(url + "?pwd=abc"), ("a-b_c", "abc"))
        for host in ("ctfile.com", "ctfile.net", "url54.ctfile.com", "x.ctfile.net", "t00y.com"):
            url = f"https://{host}/f/11-22-a"
            for note in ("?p=1234", "?passcode=1234", " 提取码1234"):
                self.assertEqual(self.ct.parse_share_url(url + note), ("11-22-a", "1234"))
        self.assertEqual(self.ct.parse_share_url(CT + "d/folder"), ("folder", ""))
        for provider, url in [(self.quark, QUARK), (self.pan, PAN), (self.ct, CT + "f/test")]:
            for bad in [url.replace(".com/", ".com.evil/").replace(".cn/", ".cn.evil/"),
                        url.replace("https:", "ftp:"), url.replace("://", "://u:p@")]:
                self.assertEqual(provider.parse_share_url(bad), ("", ""))

    async def test_public_and_missing_cookie_do_not_contact_network(self):
        for provider, cred, label in [(self.direct, self.dc, "HTTP / OpenList 直链"),
                                      (self.ct, self.cc, "城通网盘公开分享"),
                                      (self.pan, self.pc, "123云盘公开分享")]:
            self.assertFalse(provider.requires_auth)
            self.assertEqual(provider.provider_id, cred.provider)
            state = await provider.check_login(cred)
            self.assertTrue(state.logged_in)
            self.assertEqual(state.account_name, label)
            self.assertIs(await provider.refresh_credential(cred), cred)
        self.assertTrue(self.quark.requires_auth)
        self.qc.cookie = " "
        self.assertFalse((await self.quark.check_login(self.qc)).logged_in)
        with self.assertRaises(LoginExpiredError):
            await self.quark.resolve_share(QUARK, self.qc)
        self.http.assert_not_called()

    async def test_authenticated_checks(self):
        self.http.side_effect = [ok({"nickname": "Quark"}), ok({"nickname": "123"}),
                                 http_error(401), http_error(403)]
        self.assertEqual((await self.quark.check_login(self.qc)).account_name, "Quark")
        self.assertEqual(self.req().full_url, "https://drive-pc.quark.cn/1/clouddrive/member?pr=ucpro&fr=pc")
        self.assertEqual(self.req().get_header("Cookie"), self.qc.cookie)
        self.assertEqual(self.req().get_header("Origin"), "https://pan.quark.cn")
        self.assertEqual(self.req().get_header("Referer"), "https://pan.quark.cn/")
        self.pc.access_token = "token"
        self.assertEqual((await self.pan.check_login(self.pc)).account_name, "123")
        self.assertEqual(self.req().get_header("Authorization"), "Bearer token")
        self.assertFalse((await self.pan.check_login(self.pc)).logged_in)
        self.assertFalse((await self.quark.check_login(self.qc)).logged_in)

    async def test_api_errors(self):
        for provider, url, cred in [(self.quark, QUARK, self.qc), (self.pan, PAN, self.pc),
                                    (self.ct, CT + "f/file", self.cc)]:
            for code, msg, error in [(400, "提取码错误", ShareAccessDeniedError),
                                     (500, "分享已过期", ShareNotFoundError),
                                     (404, "", ShareNotFoundError), (429, "", DirectLinkRateLimited)]:
                with self.subTest(provider=provider.provider_id, code=code):
                    self.http.side_effect = [response({"code": code, "message": msg})]
                    with self.assertRaises(error):
                        await provider.resolve_share(url, cred)
            for body in [response({"code": 403, "notice": "请输入验证码"}),
                         response({"code": 200, "message": "OK", "notice": "需要验证"}),
                         ok({"notice": "请完成滑块验证"}),
                         http_error(403, "<html>CAPTCHA</html>")]:
                self.http.side_effect = [body]
                with self.assertRaisesRegex(DirectLinkError, "完成验证"):
                    await provider.resolve_share(url, cred)
        for status in (401, 403):
            self.http.side_effect = [http_error(status)]
            with self.assertRaises(LoginExpiredError):
                await self.quark.resolve_share(QUARK, self.qc)


class DirectTests(Offline):
    async def test_head_and_refresh(self):
        self.dc.raw_extra = {"headers": {"X-Test": "abc"}}
        self.dc.cookie = "sid=ok"
        self.http.side_effect = [response(**{
            "Content-Disposition": "attachment; filename*=UTF-8''..%2F%E4%B8%AD.zip",
            "Content-Length": "1234",
        })]
        info = await self.direct.resolve_share(HTTP, self.dc)
        self.assertEqual(self.req().get_method(), "HEAD")
        self.assertEqual(self.req().get_header("Cookie"), "sid=ok")
        self.assertEqual(info.files, [ShareFile(HTTP, "中.zip", 1234, False)])
        for fetch in (self.direct.fetch_direct_link, self.direct.refresh_direct_link):
            link = await fetch(info.files[0].file_id, info.share_id, self.dc)
            self.assertEqual((link.url, link.cookie, link.headers), (HTTP, "sid=ok", {"X-Test": "abc"}))
        self.http.assert_called_once()

    async def test_range_fallback(self):
        self.dc.raw_extra = {"alist_url": BASE}
        for status in (405, 501):
            self.http.side_effect = [http_error(status), response(**{
                "Content-Length": "1", "Content-Range": "bytes 0-0/98765",
            })]
            info = await self.direct.resolve_share(BASE + "/d/path/a%20b", self.dc)
            self.assertEqual(self.req(-2).get_method(), "HEAD")
            self.assertEqual(self.req().get_method(), "GET")
            self.assertEqual(self.req().get_header("Range"), "bytes=0-0")
            self.assertEqual((info.files[0].name, info.files[0].size_bytes), ("a b", 98765))

    async def test_no_retry_on_other_failures(self):
        self.dc.cookie = "sid=bad"
        for code, error in [(401, LoginExpiredError), (403, ShareAccessDeniedError),
                            (404, ShareNotFoundError), (410, ShareNotFoundError),
                            (429, DirectLinkRateLimited), (500, DirectLinkError)]:
            self.http.reset_mock()
            self.http.side_effect = [http_error(code)]
            with self.assertRaises(error):
                await self.direct.resolve_share(HTTP, self.dc)
            self.http.assert_called_once()

    async def test_openlist_listing_cached_and_refreshed_links(self):
        self.dc.raw_extra = {"alist_url": BASE + "/alist/", "headers": {"X-Secret": "secret"}}
        self.dc.access_token = "alist-token"
        self.dc.cookie = "alist-cookie"
        self.http.side_effect = [
            ok({}), ok({"name": "games", "is_dir": True}),
            ok({"content": [{"name": "sub", "is_dir": True}]}),
            ok({"content": [{"name": "a.zip", "size": 37, "raw_url": HTTP}]}),
            ok({"raw_url": HTTP + "?v=2"}),
        ]
        self.assertTrue((await self.direct.check_login(self.dc)).logged_in)
        self.assertEqual(self.req().get_method(), "GET")
        self.assertEqual(self.req().get_header("Authorization"), "alist-token")
        info = await self.direct.resolve_share(BASE + "/alist/games?pwd=123", self.dc)
        self.assertEqual(self.body(1), {"path": "/games", "password": "123"})
        self.assertEqual(self.body(2), {"path": "/games", "password": "123", "page": 1,
                                        "per_page": 0, "refresh": False})
        files = await self.direct.list_share_files(info.share_id, self.dc, folder_id=info.files[0].file_id)
        self.assertEqual(self.body()["path"], "/games/sub")
        self.assertEqual(files, [ShareFile("/games/sub/a.zip", "a.zip", 37, False)])
        link = await self.direct.fetch_direct_link(files[0].file_id, info.share_id, self.dc)
        self.assertEqual((link.url, link.cookie, link.headers), (HTTP, "", {}))
        fresh = await self.direct.refresh_direct_link(files[0].file_id, info.share_id, self.dc)
        self.assertEqual(fresh.url, HTTP + "?v=2")
        self.assertEqual(self.body(), {"path": "/games/sub/a.zip", "password": "123"})
        self.assertEqual(self.paths(), ["/alist/api/" + p for p in
                                        ("public/settings", "fs/get", "fs/list", "fs/list", "fs/get")])

    async def test_openlist_inferred_endpoints_and_cold_fetch(self):
        for suffix in ("/api/fs/get?path=%2Ffoo.zip", "/s/foo.zip", "/api/fs/list?path=/foo.zip"):
            self.http.side_effect = [ok({"name": "foo.zip", "size": 12}), ok({"raw_url": "/d/foo.zip"})]
            info = await self.direct.resolve_share(BASE + suffix, self.dc, access_code="pass")
            self.assertEqual(self.body()["path"], "/foo.zip")
            link = await DirectHttpProvider().fetch_direct_link(
                info.files[0].file_id, info.share_id, self.dc, access_code=info.access_code,
            )
            self.assertEqual(self.body(), {"path": "/foo.zip", "password": "pass"})
            self.assertEqual(link.url, BASE + "/d/foo.zip")

    async def test_off_origin_file_and_redirect(self):
        self.dc.raw_extra = {"alist_url": BASE, "headers": {"X-Secret": "hidden"}}
        self.dc.cookie, self.dc.access_token = "private", "secret"
        self.http.side_effect = [response()]
        await self.direct.resolve_share(HTTP, self.dc)
        self.assertEqual(self.req().headers, {})
        req = Request(BASE + "/d/game", headers={"Authorization": "private", "Cookie": "id",
                                                "X-Secret": "hidden"}, method="HEAD")
        redirected = _Redirect().redirect_request(req, None, 302, "", {}, HTTP)
        self.assertEqual(redirected.get_method(), "HEAD")
        self.assertEqual(redirected.headers, {})

    async def test_token_without_alist_url_is_not_sent_and_static_s_falls_back(self):
        self.dc.raw_extra = {}
        self.dc.access_token = "inferred-secret"
        self.dc.cookie = "inferred-cookie"
        # Inferred /api/fs/get must NOT leak Authorization when alist_url is missing
        self.http.side_effect = [ok({"name": "foo.zip", "size": 12}), ok({"raw_url": BASE + "/d/foo.zip"})]
        info = await self.direct.resolve_share(BASE + "/api/fs/get?path=%2Ffoo.zip", self.dc)
        self.assertIsNone(self.req(0).get_header("Authorization"))
        self.assertIsNone(self.req(0).get_header("Cookie"))
        # Static HTTP host returning HTML on /api/fs/get for /s/foo.zip falls back to HEAD probe
        self.http.reset_mock()
        self.http.side_effect = [
            http_error(404, "<html>not found</html>"),
            response(**{"Content-Length": "456"}),
            http_error(404, "<html>not found</html>"),
            response(**{"Content-Length": "456"}),
        ]
        s_info = await self.direct.resolve_share("https://static.example.org/s/foo.zip", self.dc)
        self.assertEqual(self.req(-1).get_method(), "HEAD")
        self.assertEqual(s_info.share_id, "https://static.example.org/s/foo.zip")
        self.assertEqual((s_info.files[0].name, s_info.files[0].size_bytes), ("foo.zip", 456))
        warm_link = await self.direct.fetch_direct_link(s_info.files[0].file_id, s_info.share_id, self.dc)
        self.assertEqual(warm_link.url, "https://static.example.org/s/foo.zip")
        self.assertEqual(self.http.call_count, 2)
        # Cold refresh after restart also falls back from 404 /api/fs/get to HEAD probe
        cold_link = await DirectHttpProvider().refresh_direct_link(
            s_info.files[0].file_id, s_info.share_id, self.dc, share_url=s_info.share_id,
        )
        self.assertEqual(cold_link.url, "https://static.example.org/s/foo.zip")
        self.assertEqual(self.http.call_count, 4)


QUARK_DL = "https://dl-pc.quark.cn/a.zip"


class QuarkTests(Offline):
    async def test_subfolder_save_poll_download_and_refresh(self):
        self.http.side_effect = [
            ok({"stoken": "st+"}),
            ok({"list": [{"fid": "dir", "file_name": "games", "dir": True}],
                "share": {"title": "Test"}}),
            ok({"list": [{"fid": "f1", "file_name": "a.zip", "size": "19", "share_fid_token": "ft"}]}),
            ok({"list": []}), ok({"fid": "tmp"}), ok({"task_id": "task"}),
            ok({"status": 1}), ok({"status": 2, "save_as": {"save_as_top_fids": ["personal"]}}),
            ok([{"download_url": QUARK_DL}]), ok([{"download_url": QUARK_DL + "?v=2"}]),
            ok([{"download_url": HTTP}]),
        ]
        info = await self.quark.resolve_share(QUARK + "?pwd=0000", self.qc, access_code="abcd")
        self.assertEqual(self.body(0), {"pwd_id": "qKey", "passcode": "abcd"})
        self.assertEqual(self.query(1)["pdir_fid"], "0")
        self.assertEqual(self.query(1)["stoken"], "st+")
        self.assertTrue(info.files[0].is_directory)
        files = await self.quark.list_share_files(info.share_id, self.qc, folder_id=info.files[0].file_id)
        self.assertEqual(self.query()["pdir_fid"], "dir")
        self.assertEqual(files, [ShareFile("f1", "a.zip", 19, False)])
        with patch("cloud.quark.provider.asyncio.sleep", new_callable=AsyncMock) as sleep:
            link = await self.quark.fetch_direct_link("f1", info.share_id, self.qc)
        sleep.assert_awaited_once()
        self.assertEqual(self.body(4)["file_name"], "DeckHarbor_tmp")
        self.assertEqual(self.body(5), {
            "fid_list": ["f1"], "fid_token_list": ["ft"], "to_pdir_fid": "tmp",
            "pdir_fid": "dir", "pwd_id": "qKey", "stoken": "st+", "scene": "link",
        })
        self.assertEqual(self.query(6)["task_id"], "task")
        self.assertEqual(self.body(8), {"fids": ["personal"]})
        self.assertEqual((link.url, link.cookie), (QUARK_DL, self.qc.cookie))
        self.assertEqual(link.headers["Referer"], "https://pan.quark.cn/")
        self.assertIn("User-Agent", link.headers)
        fresh = await self.quark.refresh_direct_link("f1", info.share_id, self.qc)
        self.assertEqual(fresh.url, QUARK_DL + "?v=2")
        self.assertEqual(self.body(), {"fids": ["personal"]})
        # Untrusted third-party download_url must never receive Quark cookie or headers
        ext_link = await self.quark.refresh_direct_link("f1", info.share_id, self.qc)
        self.assertEqual((ext_link.url, ext_link.cookie, ext_link.headers), (HTTP, "", {}))
        self.assertEqual(self.paths(), ["/1/clouddrive/" + path for path in (
            "share/sharepage/token", "share/sharepage/detail", "share/sharepage/detail",
            "file/sort", "file", "share/sharepage/save", "task", "task", "file/download", "file/download", "file/download",
        )])

    def _existing_folder(self):
        return [ok({"stoken": "t"}),
                ok({"list": [{"fid": "f1", "file_name": "a", "share_fid_token": "token"}]}),
                ok({"list": [{"fid": "old", "file_name": "DeckHarbor_tmp", "file_type": 0}]}),
                ok({"task_id": "one"})]

    async def test_concurrent_links_reuse_existing_folder_and_one_save(self):
        self.http.side_effect = [*self._existing_folder(),
                                 ok({"status": 2, "save_as": {"save_as_top_fids": ["saved"]}}),
                                 ok([{"download_url": HTTP}]), ok([{"download_url": HTTP}])]
        links = await asyncio.gather(self.quark.fetch_direct_link("f1", "qKey", self.qc, share_url=QUARK),
                                     self.quark.refresh_direct_link("f1", "qKey", self.qc, share_url=QUARK))
        self.assertEqual([link.url for link in links], [HTTP, HTTP])
        self.assertEqual(self.body(3)["to_pdir_fid"], "old")
        self.assertEqual(self.paths().count("/1/clouddrive/share/sharepage/save"), 1)
        self.assertEqual(self.paths().count("/1/clouddrive/share/sharepage/token"), 1)

    async def test_detail_pagination_and_root_fallback(self):
        self.http.side_effect = [
            ok({"stoken": "t"}),
            response({"metadata": {"_total": 2}, "data": {"list": [
                {"fid": "d", "dir": True, "file_name": "folder"},
            ]}}),
            response({"metadata": {"_total": 2}, "data": {"list": [
                {"fid": "f1", "file_name": "a", "share_fid_token": "token"},
            ]}}),
            ok({"list": []}), ok({}), ok({"task_id": "t"}),
            ok({"status": 2, "save_as": {"save_as_top_fids": ["saved"]}}),
            ok([{"download_url": HTTP}]),
        ]
        link = await self.quark.refresh_direct_link("f1", "qKey", self.qc, share_url=QUARK)
        self.assertEqual(link.url, HTTP)
        self.assertEqual(self.query(2)["_page"], "2")
        self.assertEqual(self.body(5)["to_pdir_fid"], "0")

    async def test_bounded_task_polling(self):
        self.http.side_effect = [*self._existing_folder(), *[ok({"status": 1}) for _ in range(12)]]
        with patch("cloud.quark.provider.asyncio.sleep", new_callable=AsyncMock):
            with self.assertRaisesRegex(DirectLinkError, "超时"):
                await self.quark.refresh_direct_link("f1", "qKey", self.qc, share_url=QUARK)
        self.assertEqual(self.paths().count("/1/clouddrive/task"), 12)

    async def test_verification_instead_of_save_stops_immediately(self):
        self.http.side_effect = [*self._existing_folder()[:2],
                                 response({"status": 403, "message": "安全验证"})]
        with self.assertRaisesRegex(DirectLinkError, "验证"):
            await self.quark.fetch_direct_link("f1", "qKey", self.qc, share_url=QUARK)
        self.assertEqual(self.http.call_count, 3)


class PanTests(Offline):
    @staticmethod
    def _item():
        return {"FileId": 9, "FileName": "test.7z", "Type": 0, "S3KeyFlag": "s3",
                "Size": "901", "Etag": "etag"}

    async def test_pages_subdirectory_and_cdn(self):
        cdn = HTTP + "?signed=a%2Bb&n=123"
        wrapped = PAN + "?params=" + quote(base64.b64encode(cdn.encode()).decode(), safe="")
        self.http.side_effect = [
            ok({"InfoList": [{"FileId": 3, "FileName": "Games", "Type": 1}], "Next": "cursor"}),
            ok({"InfoList": [self._item()], "Next": "-1"}),
            ok({"InfoList": [{**self._item(), "FileId": 10}], "Next": -1}),
            ok({"DownloadURL": wrapped}), ok({"DownloadUrl": HTTP}),
        ]
        info = await self.pan.resolve_share(PAN + "?pwd=test", self.pc)
        self.assertTrue(info.files[0].is_directory)
        self.assertEqual(info.files[1], ShareFile("9", "test.7z", 901, False))
        self.assertEqual(self.query(0), {"shareKey": "pKey", "SharePwd": "test", "ParentFileId": "0",
                                        "limit": "100", "Page": "1", "next": "1"})
        self.assertEqual((self.query()["Page"], self.query()["next"]), ("2", "cursor"))
        files = await self.pan.list_share_files(info.share_id, self.pc, folder_id=info.files[0].file_id)
        self.assertEqual(self.query()["ParentFileId"], "3")
        link = await self.pan.fetch_direct_link(files[0].file_id, info.share_id, self.pc)
        self.assertEqual(link.url, cdn)
        self.assertEqual(self.body(), {"ShareKey": "pKey", "FileID": 10, "S3keyFlag": "s3",
                                       "Size": 901, "Etag": "etag"})
        fresh = await self.pan.refresh_direct_link("10", info.share_id, self.pc)
        self.assertEqual(fresh.url, HTTP)
        self.assertEqual(self.body(-2), self.body())
        self.assertEqual(self.paths()[-2:], ["/b/api/share/download/info"] * 2)

    async def test_cold_queue_recovery_and_invalid_params(self):
        self.http.side_effect = [
            ok({"InfoList": [{"FileId": 2, "FileName": "folder", "Type": 1}]}),
            ok({"InfoList": [self._item()]}),
            ok({"DownloadURL": HTTP + "?params=!!"}),
            ok({"DownloadURL": HTTP + "?params=" + base64.b64encode(b"file:///test").decode()}),
        ]
        for _ in range(2):
            with self.assertRaises(DirectLinkError):
                await self.pan.refresh_direct_link("9", "pKey", self.pc, share_url=PAN)
        self.assertEqual(self.query(1)["ParentFileId"], "2")

    async def test_repeated_page_fails(self):
        self.http.side_effect = [ok({"InfoList": [self._item()], "Next": "1"}) for _ in range(2)]
        with self.assertRaisesRegex(DirectLinkError, "分页"):
            await self.pan.resolve_share(PAN, self.pc)


class CtfileTests(Offline):
    @staticmethod
    def _file(chk, **extra):
        return response({"code": 200, "file": {"file_id": 20, "file_name": "a.zip",
                         "file_size": "1.5 MB", "userid": 2, "file_chk": chk}, **extra})

    async def test_file_checked_url_and_refresh(self):
        self.http.side_effect = [self._file("old"), response({"code": 200, "downurl": HTTP}),
                                 self._file("new"), ok({"url": HTTP + "?v=2"})]
        info = await self.ct.resolve_share(CT + "f/2-20-abc?p=9988", self.cc)
        self.assertEqual(info.files, [ShareFile("20", "a.zip", 1572864, False)])
        self.assertEqual(self.query()["passcode"], "9988")
        link = await self.ct.fetch_direct_link("20", info.share_id, self.cc)
        self.assertEqual(link.headers, {"Referer": "https://www.ctfile.com/"})
        self.assertEqual(link.url, HTTP)
        self.assertEqual(self.query()["file_chk"], "old")
        self.assertEqual((self.query()["uid"], self.query()["fid"]), ("2", "20"))
        fresh = await self.ct.refresh_direct_link("20", info.share_id, self.cc)
        self.assertEqual(self.query(-2)["f"], "2-20-abc")
        self.assertEqual(self.query()["file_chk"], "new")
        self.assertEqual(fresh.url, HTTP + "?v=2")
        self.assertEqual(self.paths(), ["/getfile.php", "/get_file_url.php"] * 2)

    async def test_folder_and_missing_check(self):
        self.http.side_effect = [
            response({"aaData": [{"folder_id": "sub", "file_name": "Nested", "is_dir": 1}]}),
            response({"aaData": [{"file_id": "20", "file_name": "a.zip", "file_size": 100}]}),
            self._file("valid"), response({"downurl": HTTP}),
        ]
        info = await self.ct.resolve_share(CT + "d/dir 提取码: 9876", self.cc)
        self.assertTrue(info.files[0].is_directory)
        files = await self.ct.list_share_files(info.share_id, self.cc, folder_id=info.files[0].file_id)
        self.assertEqual(self.query()["d"], "dir")
        self.assertEqual(self.query()["folder_id"], "sub")
        self.assertEqual(files[0].size_bytes, 100)
        link = await self.ct.fetch_direct_link("20", info.share_id, self.cc)
        self.assertEqual(self.query(-2)["passcode"], "9876")
        self.assertEqual(link.url, HTTP)
        self.assertEqual(self.paths(), ["/getdir.php", "/getdir.php", "/getfile.php", "/get_file_url.php"])

    async def test_vip_and_expired_metadata(self):
        self.http.side_effect = [self._file("", is_vip="1", vip_dx_url=HTTP),
                                 self._file("", is_vip="0", vip_dx_url=HTTP)]
        info = await self.ct.resolve_share(CT + "f/key", self.cc)
        link = await self.ct.fetch_direct_link("20", info.share_id, self.cc)
        self.assertEqual(link.url, HTTP)
        self.http.assert_called_once()
        with self.assertRaises(DirectLinkExpiredError):
            await self.ct.refresh_direct_link("20", info.share_id, self.cc)

    async def test_cold_directory_resume_recovers_distinct_public_code(self):
        cold_ct = CtfileProvider()
        self.http.side_effect = [
            response({"aaData": [{"folder_id": "sub", "file_name": "Sub", "is_dir": 1}]}),
            response({"aaData": [{"file_id": "20", "file_code": "2-20-pub", "file_name": "a.zip", "file_size": 100}]}),
            self._file("chk99"),
            response({"downurl": HTTP}),
        ]
        link = await cold_ct.fetch_direct_link("20", "dir", self.cc, share_url=CT + "d/dir?p=1234")
        self.assertEqual(link.url, HTTP)
        self.assertEqual(self.query(-2)["f"], "2-20-pub")
        self.assertEqual(self.query(-1)["file_chk"], "chk99")


if __name__ == "__main__":
    unittest.main()
