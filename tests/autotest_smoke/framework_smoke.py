"""
framework_smoke — pybaibao autotest 框架链轻量真浏览器冒烟（无头，零外部依赖）。

本地起迷你 HTTP 服务（页面由该服务直接输出——**不能走 file:// 加载**：file:// 源下页面内
fetch('/prod/...') 相对路径会解析成 file:///prod/... 静默失败，且跨源还引 CORS；同源 HTTP 一并解决。
含登录/验证码/业务/401 协议端点），
在真 Chromium 无头浏览器里过一遍：launch_browser / NetWatch（真 context 事件）/
TokenSession（真服务端 401 重登重放）/ ep_widgets / BasePage 薄委托 / tables /
recorder。跑通 = 框架链闭环（IMP 登录配方除外——那需要真凭据）。
"""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright

from baibao.autotest.api.token_session import TokenSession, TokenSessionCfg
from baibao.autotest.browser import launch_browser
from baibao.autotest.netwatch import NetWatch, NetWatchCfg
from baibao.autotest.page import BasePage, ep_widgets, tables
from baibao.autotest.recorder import CaseRecorder
from baibao.autotest.textutil import num_eq, to_int

PORT = 0                                    # 0 = 系统动态分配（CI/并行安全）
TOKEN_N = [0]            # 登录令牌版本：echo 只认最新
PAGE = 0                 # 表格当前页（客户端翻页）

HTML = """<!DOCTYPE html><html><head><meta charset="utf-8"><style>
body{font-family:sans-serif;padding:20px}
.el-dialog,.el-message-box,.el-drawer,.page-overlay{display:none;position:fixed;
  border:1px solid #999;background:#fff;padding:20px;z-index:20}
.el-dialog{top:220px;left:80px;width:360px}
.el-message-box{top:300px;left:160px;width:320px}
.el-drawer{top:140px;right:20px;width:260px}
.page-overlay{top:0;left:0;right:0;bottom:0}
.el-dialog.open,.el-message-box.open,.el-drawer.open,.page-overlay.open{display:block}
.el-message{position:fixed;top:10px;right:10px;background:#f0f9eb;padding:8px 14px;z-index:30}
table{border-collapse:collapse}th,td{border:1px solid #ccc;padding:4px 12px}
</style></head><body>
<h3>autotest framework smoke</h3>
<div>
 <button onclick="doSearch()">do-search</button>
 <button onclick="doSave()">do-save</button>
 <button onclick="doOther()">do-other-write</button>
 <button onclick="doHard()">do-hard-delete</button>
 <button onclick="openDlg()">open-dialog</button>
 <button onclick="openMb()">open-msgbox</button>
 <button onclick="openDrawer()">open-drawer</button>
 <button onclick="showToast()">show-toast</button>
</div>
<div class="el-dialog" id="dlg"><div class="el-dialog__title">示例弹窗</div>
  <div class="el-dialog__footer"><button onclick="hide('dlg')">取消</button></div>
  <button class="el-dialog__headerbtn" onclick="hide('dlg')">x</button></div>
<div class="el-message-box" id="mb"><p class="mb-text">确认提交该操作吗？</p>
  <button onclick="hide('mb')">确定</button><button onclick="hide('mb')">取消</button></div>
<div class="el-drawer" id="drw"><div class="el-drawer__header">操作日志</div>
  <button class="el-drawer__headerbtn" onclick="hide('drw')">x</button></div>
<div class="el-table__header-wrapper"><table><tr><th>序号</th><th>名称</th><th>数量</th></tr></table></div>
<div class="el-table__body-wrapper"><table id="tbody"></table></div>
<div class="el-pagination"><button class="btn-prev" onclick="prevPage()" disabled>&lt;</button>
  <button class="btn-next" onclick="nextPage()">&gt;</button></div>
<script>
let PAGE = 0
function hide(id){document.getElementById(id).classList.remove('open')}
function openDlg(){document.getElementById('dlg').classList.add('open')}
function openMb(){document.getElementById('mb').classList.add('open')}
function openDrawer(){document.getElementById('drw').classList.add('open')}
function showToast(){const d=document.createElement('div');d.className='el-message';
  d.textContent='操作成功';document.body.appendChild(d);setTimeout(()=>d.remove(),2500)}
async function post(u,b){await fetch(u,{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify(b||{})});render()}
function doSearch(){post('/prod/thing/search',{pageNum:PAGE})}
function doSave(){post('/prod/thing/save',{qty:5})}
function doOther(){post('/prod/other/write',{})}
function doHard(){post('/prod/thing/hard-delete',{})}
function nextPage(){PAGE=Math.min(PAGE+1,1);render()}
function prevPage(){PAGE=Math.max(PAGE-1,0);render()}
function render(){const rows=PAGE===0?[['1','alpha','1,234'],['2','beta','567']]
  :[['3','gamma','890']];document.getElementById('tbody').innerHTML=
  rows.map(r=>'<tr><td>'+r[0]+'</td><td>'+r[1]+'</td><td>'+r[2]+'</td></tr>').join('');
  document.querySelector('.btn-prev').disabled=PAGE===0;
  document.querySelector('.btn-next').disabled=PAGE===1}
render()
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _json(self, obj: dict[str, Any], status: int = 200) -> None:
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/":
            body = HTML.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/system/captcha/image":
            self._json({"data": {"captchaId": "cid-smoke"}})
            return
        self._json({"_text_page": self.path})

    def do_POST(self) -> None:
        n = int(self.headers.get("Content-Length") or 0)
        req_body = json.loads(self.rfile.read(n) or b"{}")
        if self.path == "/system/login":
            if req_body.get("account") == "smoke" and req_body.get("password") == "smoke-pw":
                TOKEN_N[0] += 1
                self._json({"data": {"token": f"tok-{TOKEN_N[0]}"}})
            else:
                self._json({"code": 500, "msg": "bad credentials"})
            return
        if self.path == "/api/echo":
            if self.headers.get("Authorization") != f"tok-{TOKEN_N[0]}":
                self._json({"code": 401, "msg": "token 失效"})
            else:
                self._json({"code": 200, "data": "hi"})
            return
        if self.path == "/prod/thing/search":
            self._json({"code": 200, "data": {"rows": [1, 2, 3], "req": req_body}})
            return
        if self.path == "/prod/thing/save":
            self._json({"code": 200, "data": {"saved": req_body}})
            return
        self._json({"code": 200, "data": "ok"})


def main() -> None:
    rec = CaseRecorder(run_tag=f"smoke-{time.strftime('%m%d%H%M')}", jsonl_path="smoke.jsonl")
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"

    with sync_playwright() as p:
        browser = launch_browser(p, headless=True)
        ctx = browser.new_context()
        page = ctx.new_page()
        page.set_default_timeout(8000)
        nw_cfg = NetWatchCfg.build(
            include_prefixes=("/prod/", "/biz/"),
            read_frags=("/search",),
            hard_endswith=(("hard-del", "/hard-delete"),),
            other_write_kind="unexpected-write",
        )
        watch = NetWatch(ctx, nw_cfg)

        # ---- ① 页面加载 + NetWatch 真事件 ----
        page.goto(base + "/")
        page.wait_for_timeout(500)
        m = watch.mark()
        page.click("button:has-text('do-search')")
        page.wait_for_timeout(600)
        read = watch.last_ok_body(m, "/search")
        rec.record("NW-read", len(watch.bodies_since(m, "/search")) >= 1 and read is not None
                   and read["data"]["rows"] == [1, 2, 3],
                   f"read 捕获={len(watch.bodies_since(m, '/search'))}")
        page.click("button:has-text('do-save')")
        page.wait_for_timeout(600)
        page.click("button:has-text('do-other-write')")
        page.wait_for_timeout(600)
        page.click("button:has-text('do-hard-delete')")
        page.wait_for_timeout(600)
        hard = watch.hard_counts()
        rec.record("NW-violations",
                   hard.get("hard-del") == 1 and hard.get("unexpected-write") == 2,
                   f"hard_counts={hard}")

        # ---- ② ep_widgets 弹层清场（真 DOM） ----
        page.click("button:has-text('open-dialog')")
        page.click("button:has-text('open-msgbox')")
        page.click("button:has-text('open-drawer')")
        page.wait_for_timeout(300)
        before = (page.locator(".el-dialog.open").count()
                  + page.locator(".el-message-box.open").count()
                  + page.locator(".el-drawer.open").count())
        ep_widgets.close_any_dialog(page)
        after = (page.locator(".el-dialog.open").count()
                 + page.locator(".el-message-box.open").count()
                 + page.locator(".el-drawer.open").count())
        rec.record("ep_widgets-clear", before == 3 and after == 0, f"三层弹层 {before}->{after}")

        # ---- ③ confirm_box_accept（message-box 确定链） ----
        page.click("button:has-text('open-msgbox')")
        page.wait_for_timeout(200)
        txt = ep_widgets.confirm_box_accept(page, expect_frag="确认提交")
        closed = page.locator(".el-message-box.open").count() == 0
        rec.record("confirm_box_accept", "确认提交" in txt and closed, f"文案={txt!r} 已关={closed}")

        # ---- ④ BasePage 薄委托 ----
        page.click("button:has-text('open-dialog')")
        page.click("button:has-text('open-drawer')")
        page.wait_for_timeout(200)
        bp = BasePage(page)
        bp.close_all_dialogs()
        n_left = (page.locator(".el-dialog.open").count()
                  + page.locator(".el-drawer.open").count())
        rec.record("BasePage-delegate", n_left == 0, f"委托清场后残留={n_left}")

        # ---- ⑤ toast 捕捉 ----
        page.click("button:has-text('show-toast')")
        t = ep_widgets.poll_toast(page, ".el-message", "成功", rounds=6)
        rec.record("poll_toast", t == "操作成功", f"toast={t!r}")

        # ---- ⑥ tables 按表头读列 + 翻页 ----
        cells = tables.column_cells_by_header(page, "数量")
        texts = tables.cells_texts(cells) if cells else []
        page.click(".btn-next")
        page.wait_for_timeout(300)
        trs = page.locator(".el-table__body-wrapper tr")
        row2 = tables.read_row(page, trs.first, ["序号", "名称", "数量"])
        tables.page_prev_to_first(page, page)
        back = page.locator(".el-table__body-wrapper tr")
        row1 = tables.read_row(page, back.first, ["序号", "名称", "数量"])
        rec.record("tables", texts == ["1,234", "567"] and row2.get("名称") == "gamma"
                   and row1.get("名称") == "alpha"
                   and num_eq(row1.get("数量"), 1234)
                   and to_int(row2.get("序号")) == 3,
                   f"p1={texts} p2={row2} 回p1={row1}")

        ctx.close()
        browser.close()

    # ---- ⑦ TokenSession 真服务端：401 自动重登重放 ----
    auth_state = Path("smoke.auth.json")
    auth_state.write_text(json.dumps({"origins": [
        {"origin": f"127.0.0.1:{PORT}",
         "localStorage": [{"name": "smokeToken", "value": "tok-stale"}]}]}), encoding="utf-8")
    cfg = TokenSessionCfg(
        base_url=base, login_path="/system/login", captcha_path="/system/captcha/image",
        auth_state=auth_state, token_state_key="smokeToken", timeout_s=5)
    api = TokenSession(cfg, "smoke", "smoke-pw")
    out = api.post("/api/echo", {"n": 1})
    rec.record("TokenSession-401-replay", out.get("code") == 200 and out.get("data") == "hi",
               f"echo 结果={out} 重登后 token={api.token}")
    bad = api.post("/api/echo", {"n": 2})
    rec.record("TokenSession-fresh-token", bad.get("code") == 200, f"新令牌续用={bad}")

    # ---- ⑧ recorder 兜底语义 ----
    def _pre_fail() -> None:
        rec.require(False, "TC-SKIP", "锚")
    rec.run_case("TC-SKIP", _pre_fail)
    rec.record("textutil", num_eq("1,234", 1234) and to_int(" 7 ") == 7, "num_eq/to_int")

    srv.shutdown()
    print("\n" + rec.summary_line())
    real_fail = [r for r in rec.failed if not str(r[2]).startswith("BLOCKED")]
    raise SystemExit(1 if real_fail else 0)


if __name__ == "__main__":
    main()
