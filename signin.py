import fcntl
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, unquote_to_bytes, urlencode
from zoneinfo import ZoneInfo

from browser import ORIGIN, SignInError, TiebaBrowser

STATE = Path("/var/lib/tieba-signin")
RETRYABLE = {1102, "network"}
ABORT = {2050002, 330004, "login", "access", "browser"}


def open_session():
    try:
        cookies = json.loads((STATE / "session.json").read_text())
    except (FileNotFoundError, ValueError) as error:
        raise SignInError("login", "缺少可用的百度登录会话") from error
    browser_cookies = []
    for item in cookies:
        name = item["name"]
        domain = item["domain"].lstrip(".")
        account_cookie = name in ("BDUSS", "BDUSS_BFESS") and domain in ("baidu.com", "tieba.baidu.com")
        tieba_cookie = name == "STOKEN" and domain == "tieba.baidu.com"
        if not (account_cookie or tieba_cookie):
            continue
        expires = item.get("expires", -1)
        if 0 < expires <= time.time() or not item["value"]:
            continue
        cookie = {"name": name, "value": item["value"], "url": ORIGIN,
                  "path": item.get("path", "/"), "secure": True, "httpOnly": True}
        if expires > 0:
            cookie["expires"] = expires
        browser_cookies.append(cookie)
    if not browser_cookies:
        raise SignInError("login", "百度登录会话已过期")
    return TiebaBrowser(STATE, browser_cookies)


def get(opener, route, data=None):
    return opener.fetch(route, data)


def followed_forums(opener):
    forums = {}
    tbs = ""
    for page in range(1, 31):
        text = get(opener, f"/f/like/mylike?ie=utf-8&pn={page}&rn=200")
        if not tbs:
            match = re.search(r'["\x27]?\btbs\b["\x27]?\s*[=:]\s*["\x27]([a-zA-Z0-9]{8,})["\x27]', text)
            if match:
                tbs = match[1]
        added = {}
        if text.lstrip().startswith("{"):
            try:
                data = json.loads(text).get("data") or {}
            except ValueError:
                raise SignInError("network", "关注列表格式异常") from None
            for item in data.get("like_forum", []):
                name = item.get("forum_name") or item.get("name")
                if name:
                    added[name] = item.get("forum_id") or item.get("id") or ""
            forums.update(added)
            if not data.get("has_more"):
                break
            continue
        for row in re.findall(r"<tr\b[^>]*>.*?</tr>", text, re.I | re.S):
            match = re.search(r'\bhref=["\x27](?:https?://tieba\.baidu\.com)?(/f\?[^"\x27]+)', row, re.I)
            if not match:
                continue
            query = match[1].replace("&amp;", "&").partition("?")[2]
            kw = re.search(r"(?:^|&)kw=([^&]+)", query)
            if not kw:
                continue
            raw = unquote_to_bytes(kw[1].replace("+", " "))
            try:
                name = raw.decode("utf-8")
            except UnicodeDecodeError:
                name = raw.decode("gbk", errors="replace")
            added[name] = parse_qs(query).get("fid", [""])[0]
        if not added:
            if not forums and re.search(r"passport\.baidu\.com/v2/\?login", text, re.I):
                raise SignInError("login", "贴吧关注列表返回登录页")
            break
        if added.keys() <= forums.keys():
            break
        forums.update(added)
    if not forums:
        raise SignInError("access", "关注列表未返回可签到的贴吧")
    if not tbs:
        try:
            data = json.loads(get(opener, "/dc/common/tbs"))
            tbs = data.get("tbs") or ""
        except (SignInError, ValueError):
            pass
    return forums, tbs


def sign(opener, name, forum_id, tbs):
    fields = {"kw": name, "ie": "utf-8", "tbs": tbs or "null"}
    if forum_id:
        fields["fid"] = forum_id
    text = get(opener, "/sign/add", urlencode(fields).encode("ascii"))
    try:
        data = json.loads(text)
        code = int(data.get("no", data.get("error_code", -1)))
    except (ValueError, TypeError, AttributeError):
        raise SignInError("access", "签到接口未返回可识别结果") from None
    if code not in (0, 1101):
        raise SignInError(code, f"签到接口返回 {code}")
    return code


def write_state(state):
    target = STATE / "last-run.json"
    partial = target.with_suffix(".tmp")
    partial.write_text(json.dumps(state, ensure_ascii=False))
    partial.replace(target)


def run():
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    try:
        state = json.loads((STATE / "last-run.json").read_text())
    except (FileNotFoundError, ValueError):
        state = {}
    if state.get("date") != today:
        state = {"date": today, "attempt": 0, "status": "running", "results": {}}
    if state["status"] in ("success", "stopped", "failed"):
        print(f"当天任务已有结果 {state['status']}", flush=True)
        return 0
    if state["status"] != "running" or not state["attempt"]:
        state["attempt"] += 1
    state["status"] = "running"
    write_state(state)
    try:
        with open_session() as opener:
            forums, tbs = followed_forums(opener)
            for name, forum_id in forums.items():
                if name in state["results"] and state["results"][name] not in RETRYABLE:
                    continue
                try:
                    state["results"][name] = sign(opener, name, forum_id, tbs)
                except SignInError as error:
                    if error.code in ABORT:
                        raise
                    state["results"][name] = error.code
                write_state(state)
                time.sleep(1)
    except SignInError as error:
        retry = error.code in RETRYABLE and state["attempt"] < 2
        state["status"] = "retry" if retry else "stopped"
        state["error"] = str(error)
        write_state(state)
        print(str(error), flush=True)
        return 75 if retry else 77

    results = [state["results"][name] for name in forums]
    signed = results.count(0)
    already = results.count(1101)
    failed = len(results) - signed - already
    retry = state["attempt"] < 2 and any(code in RETRYABLE for code in results)
    state["status"] = "retry" if retry else ("failed" if failed else "success")
    state["summary"] = {"total": len(results), "signed": signed, "already": already, "failed": failed}
    state.pop("error", None)
    write_state(state)
    print(f"关注 {len(results)} 个，签到成功 {signed}，已签 {already}，失败 {failed}", flush=True)
    return 75 if retry else (78 if failed else 0)


if __name__ == "__main__":
    os.umask(0o077)
    with (STATE / "run.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("已有签到任务在运行", flush=True)
            sys.exit(0)
        sys.exit(run())
