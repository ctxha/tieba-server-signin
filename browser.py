import json
import os
import select
import subprocess
import tempfile
import time

ORIGIN = "https://tieba.baidu.com"
FOLLOWED = "/f/like/mylike"


class SignInError(Exception):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


class TiebaBrowser:
    def __init__(self, state, cookies):
        self.state = state
        self.cookies = cookies
        self.process = None
        self.profile = None
        self.session = None
        self.request_id = 0
        self.buffer = b""

    def __enter__(self):
        try:
            self.profile = tempfile.TemporaryDirectory(prefix="browser-", dir=self.state)
            self.process = subprocess.Popen(
                [
                    "/bin/sh", "-c", 'exec 3<&0 4>&1; exec "$@" < /dev/null >&2',
                    "tieba-browser", "/usr/bin/google-chrome-stable",
                    "--headless", "--no-first-run", "--no-default-browser-check",
                    "--disable-background-networking", "--disable-extensions", "--disable-sync",
                    "--disable-gpu", "--password-store=basic", "--remote-debugging-pipe",
                    f"--user-data-dir={self.profile.name}", "about:blank",
                ],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env={**os.environ, "HOME": str(self.state)},
            )
            targets = self.command("Target.getTargets", timeout=20)["targetInfos"]
            tab = next(target for target in targets if target["type"] == "page")
            self.session = self.command("Target.attachToTarget", {
                "targetId": tab["targetId"], "flatten": True,
            })["sessionId"]
            self.command("Network.setCookies", {"cookies": self.cookies}, self.session)
            navigation = self.command("Page.navigate", {
                "url": f"{ORIGIN}{FOLLOWED}?ie=utf-8&pn=1&rn=200",
            }, self.session, timeout=25)
            if navigation.get("errorText"):
                raise SignInError("network", f"打开贴吧失败（{navigation['errorText']}）")
            self.wait_for_page()
            return self
        except BaseException:
            self.close()
            raise

    def __exit__(self, *_):
        self.close()

    def close(self):
        if self.process is not None:
            if self.process.poll() is None:
                try:
                    self.command("Browser.close", timeout=3)
                except SignInError:
                    pass
                try:
                    self.process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
            self.process.stdin.close()
            self.process.stdout.close()
        if self.profile is not None:
            self.profile.cleanup()

    def command(self, method, params=None, session=None, timeout=12):
        self.request_id += 1
        request = {"id": self.request_id, "method": method, "params": params or {}}
        if session:
            request["sessionId"] = session
        try:
            self.process.stdin.write(json.dumps(request).encode("utf-8") + b"\x00")
            self.process.stdin.flush()
        except BrokenPipeError:
            raise SignInError("network", "签到浏览器已退出") from None
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            while b"\x00" in self.buffer:
                raw, self.buffer = self.buffer.split(b"\x00", 1)
                replies = json.loads(raw)
                if replies.get("id") != self.request_id:
                    continue
                if "error" in replies:
                    raise SignInError("browser", f"签到浏览器指令失败（{method}）")
                return replies["result"]
            wait = max(0, deadline - time.monotonic())
            readable, _, _ = select.select([self.process.stdout], [], [], wait)
            if not readable:
                break
            chunk = os.read(self.process.stdout.fileno(), 65536)
            if not chunk:
                raise SignInError("network", "签到浏览器未能启动或提前退出")
            self.buffer += chunk
        raise SignInError("network", f"签到浏览器等待超时（{method}）")

    def evaluate(self, expression, timeout=12):
        output = self.command("Runtime.evaluate", {
            "expression": expression, "returnByValue": True, "awaitPromise": True,
        }, self.session, timeout)
        if "exceptionDetails" in output:
            raise SignInError("network", "贴吧页面请求失败")
        return output["result"].get("value")

    def wait_for_page(self):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            page = self.evaluate("({origin:location.origin,path:location.pathname,ready:document.readyState})")
            if page["origin"] == "https://passport.baidu.com":
                raise SignInError("login", "百度要求重新登录")
            if page["origin"] == ORIGIN and page["path"] == FOLLOWED and page["ready"] != "loading":
                return
            time.sleep(0.25)
        raise SignInError("access", "浏览器未能进入贴吧关注列表")

    def fetch(self, route, data=None):
        if not route.startswith("/") or route.startswith("//"):
            raise SignInError("access", "贴吧请求地址无效")
        options = {"route": route, "body": data.decode("ascii") if data is not None else None}
        response = self.evaluate(
            """(async ({route, body}) => {
                if (location.origin !== 'https://tieba.baidu.com') return {wrongOrigin:true};
                const headers = {Accept: 'text/html, application/json'};
                if (body !== null) Object.assign(headers, {
                    Accept: 'application/json, text/plain, */*',
                    'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
                    'X-Requested-With': 'XMLHttpRequest'
                });
                if (route.endsWith('/sign_pc')) headers.tb_client_type = '20';
                const res = await fetch(route, {
                    method: body === null ? 'GET' : 'POST', body, headers,
                    credentials: 'same-origin', mode: 'same-origin', redirect: 'manual',
                    referrer: body === null ? undefined : 'https://tieba.baidu.com/f',
                    cache: 'no-store', signal: AbortSignal.timeout(15000)
                });
                if (res.type === 'opaqueredirect') return {redirect:true};
                if (!res.ok) return {status:res.status};
                const charset = /charset=([a-z0-9-]+)/i.exec(res.headers.get('Content-Type') || '')?.[1];
                return {status:res.status,text:new TextDecoder(charset || 'utf-8').decode(await res.arrayBuffer())};
            })(""" + json.dumps(options) + ")",
            timeout=20,
        )
        if response.get("wrongOrigin") or response.get("redirect"):
            raise SignInError("login", "贴吧要求重新登录")
        if "text" in response:
            return response["text"]
        status = response["status"]
        code = "network" if status >= 500 or status == 408 else "access"
        raise SignInError(code, f"贴吧返回 HTTP {status}")
