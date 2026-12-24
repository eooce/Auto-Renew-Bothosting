#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os, re, sys, time, random, shutil, requests, subprocess,ctypes
from seleniumbase import SB

# Windows 控制台默认 cp1252/GBK, 输出中文/emoji 会 UnicodeEncodeError; 强制 UTF-8
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# 环境变量配置(可以直接私库在双引号里填写)
EMAIL         = os.environ.get("EMAIL") or "wxxuux@gmail.com"           # 邮箱必填，登录和通知使用
PASSWORD      = os.environ.get("PASSWORD") or "Lkwn36257@"        # 主用密码登录方式, 失败时才使用,必须填写
TG_CHAT_ID    = os.environ.get("TG_CHAT_ID") or "6018078561"      # TG chat id,不填写不通知，需和bot token一起填写生效
TG_BOT_TOKEN  = os.environ.get("TG_BOT_TOKEN") or "7535846002:AAF-b51hzSRufs1UGt6o-9hZEvVB5wwMJOM"    # TG bot token 

BASE_URL = "https://bot-hosting.net"

if not (EMAIL and PASSWORD):
    print("ℹ️ 未配置 EMAIL 和 PASSWORD,脚本终止。")
    sys.exit(1)

# 发送tg通知
def send_telegram_message(message: str):
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        print("⚠️ Telegram 未配置，跳过通知")
        return
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    try:
        requests.post(url, json={"chat_id": TG_CHAT_ID, "text": message}, timeout=10)
        print("✅ Telegram 通知已发送")
    except Exception as e:
        print(f"❌ Telegram 发送失败: {e}")

# 通知格式
def format_notification(status: str, extra: str = "", error: str = "", expiry_date: str = "") -> str:
    local_time = time.gmtime(time.time() + 8 * 3600)
    now = time.strftime("%Y-%m-%d %H:%M:%S", local_time)
    if '@' in EMAIL:
        name, domain = EMAIL.split('@', 1)
        if len(name) > 4:
            masked_email = f"{name[:2]}****{name[-2:]}@{domain}"
        else:
            masked_email = f"{name}@{domain}"
    else:
        masked_email = EMAIL[:2] + '****' 
    
    lines = [
        "🇫🇮 Bot-hosting 续期通知",
        "",
        f"{status}",
        f"👤 登录账户: {masked_email}",
    ]
    if expiry_date:
        lines.append(f"📅 到期时间: {expiry_date}")
    if extra:
        lines.append(extra)
    if error:
        lines.append(f"⚠️ 错误信息: {error}")
    lines.append(f"⏱️ 登录时间: {now}")
    return "\n".join(lines)

# ---------- 基础工具 ----------
def js(sb, script, default=None, errors=None):
    """执行注入 JS; execute_script 失败时退回 sb.cdp.evaluate。"""
    try:
        result = sb.execute_script(script)
        return default if result is None else result
    except Exception as e:
        if errors is not None:
            errors.append(f"execute_script: {type(e).__name__}: {e}")
        try:
            result = sb.cdp.evaluate("(function(){ " + script + " })()")
            return default if result is None else result
        except Exception as e2:
            if errors is not None:
                errors.append(f"cdp.evaluate: {type(e2).__name__}: {e2}")
            return default

# Turnstile 定位失败时的现场诊断快照
def diag_turnstile_dom(sb, errors=None):
    snap = js(sb, """
        var out = [];
        var ifr = document.querySelectorAll('iframe');
        out.push('top-doc iframes: ' + ifr.length);
        for (var i = 0; i < ifr.length; i++) {
            var r = ifr[i].getBoundingClientRect();
            out.push('iframe w=' + Math.round(r.width) + ' h=' + Math.round(r.height) + ' src=' + (ifr[i].src || '').slice(0, 90));
        }
        var ts = document.querySelectorAll('[class*="turnstile"], [id*="turnstile"], input[name="cf-turnstile-response"]');
        out.push('turnstile-ish elements: ' + ts.length);
        for (var j = 0; j < ts.length; j++) {
            var rr = ts[j].getBoundingClientRect();
            var cls = (typeof ts[j].className === 'string') ? ts[j].className : (ts[j].getAttribute('class') || '');
            out.push(' - ' + ts[j].tagName + ' class=' + cls + ' w=' + Math.round(rr.width) + ' h=' + Math.round(rr.height));
        }
        out.push('window.turnstile=' + (typeof window.turnstile) + ' readyState=' + document.readyState);
        return out.join('\\n');
    """, "")
    for line in str(snap).splitlines():
        print("   [diag] " + line)
    if errors:
        for err in errors:
            print("   [diag][exec-error] " + str(err)[:200])

# ---------- Turnstile 逻辑 (移植自 cloudflare-turnstile-skill/scripts/turnstile_solver.py) ----------
# 三级点击: OS级真实点击 > CDP坐标点击 > cdp.click_captcha; 以隐藏域 token 判定是否通过。
# 本机为 Windows + 175% DPI, Tier-1 坐标换算已按 devicePixelRatio 校正。

# Turnstile token（官方 JS 接口 或 表单隐藏域），未通过时为空串
TURNSTILE_TOKEN_JS = """
try { if (window.turnstile && window.turnstile.getResponse) {
        var t = window.turnstile.getResponse(); if (t) return t; } } catch (e) {}
var el = document.querySelector('input[name="cf-turnstile-response"]');
return el ? (el.value || '') : '';
"""

TURNSTILE_EXISTS_JS = """
return document.querySelector(
    'input[name="cf-turnstile-response"], iframe[src*="challenges.cloudflare.com"], .cf-turnstile'
) !== null;
"""

# 定位复选框组件, 返回其左缘 + 复选框中心处的视口坐标
TS_COORDS_JS = """
function findWidget(root) {
    var els = root.querySelectorAll(
        'iframe[src*="challenges.cloudflare.com"], .cf-turnstile, [id*="cf-chl"]');
    for (var i = 0; i < els.length; i++) {
        var r = els[i].getBoundingClientRect();
        if (r.width > 50 && r.height > 20) return els[i];
    }
    var all = root.querySelectorAll('*');
    for (var j = 0; j < all.length; j++) {
        if (all[j].shadowRoot) {
            var f = findWidget(all[j].shadowRoot);
            if (f) return f;
        }
    }
    return null;
}
function boxFromTokenInput() {
    var el = document.querySelector('input[name="cf-turnstile-response"]');
    var cur = el ? el.parentElement : null;
    for (var k = 0; k < 6 && cur; k++) {
        var r = cur.getBoundingClientRect();
        if (r.width > 100 && r.width < 600 && r.height > 30 && r.height < 140) return cur;
        cur = cur.parentElement;
    }
    return null;
}
var hit = findWidget(document) || boxFromTokenInput();
if (!hit) return null;
var hr = hit.getBoundingClientRect();
if (hr.y < 0 || hr.y + hr.height > window.innerHeight) {
    try { hit.scrollIntoView({block: "center"}); } catch (e) {}
    hr = hit.getBoundingClientRect();
}
return {cx: Math.round(hr.x + %d), cy: Math.round(hr.y + hr.height / 2)};
"""

# 现场状态快照: iframe 是否可见/位置、容器尺寸、token 长度、窗口几何
TURNSTILE_STATE_JS = """
function findWidget(root) {
    var els = root.querySelectorAll(
        'iframe[src*="challenges.cloudflare.com"], .cf-turnstile, [id*="cf-chl"]');
    for (var i = 0; i < els.length; i++) {
        var r = els[i].getBoundingClientRect();
        if (r.width > 50 && r.height > 20) return els[i];
    }
    var all = root.querySelectorAll('*');
    for (var j = 0; j < all.length; j++) {
        if (all[j].shadowRoot) {
            var f = findWidget(all[j].shadowRoot);
            if (f) return f;
        }
    }
    return null;
}
var w = findWidget(document);
var ifr = null, ifrSrc = '';
if (w && w.tagName === 'IFRAME') {
    var wr = w.getBoundingClientRect();
    ifr = {x: Math.round(wr.x), y: Math.round(wr.y), w: Math.round(wr.width), h: Math.round(wr.height)};
    ifrSrc = (w.src || '').slice(0, 90);
}
var inp = document.querySelector('input[name="cf-turnstile-response"]');
var box = inp && inp.parentElement ? inp.parentElement.firstElementChild : null;
var allIfr = document.querySelectorAll('iframe').length;
var tok = '';
try { if (window.turnstile && window.turnstile.getResponse) tok = window.turnstile.getResponse() || ''; } catch (e) {}
if (!tok && inp) tok = inp.value || '';
// 组件外壳 (CF 渲染时创建, 300x72 左右); 即使 iframe 在 closed shadow root 里
// 看不到, 这个外壳也一定在, 用它判断组件是否已渲染。
var wrapRect = null;
if (inp && inp.parentElement) {
    var wr = inp.parentElement.getBoundingClientRect();
    wrapRect = {x: Math.round(wr.x), y: Math.round(wr.y), w: Math.round(wr.width), h: Math.round(wr.height)};
}
var env = {};
try {
    env.tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
    env.wd = navigator.webdriver;
    env.lang = navigator.language;
    env.focus = document.hasFocus();
    env.vis = document.visibilityState;
    var c = document.createElement('canvas');
    var g = c.getContext('webgl') || c.getContext('experimental-webgl');
    if (g) {
        var d = g.getExtension('WEBGL_debug_renderer_info');
        env.gl = d ? g.getParameter(d.UNMASKED_RENDERER_WEBGL) : 'webgl';
    } else { env.gl = 'none'; }
} catch (e) { env.err = String(e); }
return {iframe: ifr, iframeSrc: ifrSrc, iframes: allIfr,
        box: box ? [box.offsetWidth, box.offsetHeight, box.innerHTML.length] : null,
        present: !!inp, wrapRect: wrapRect,
        token: tok.length, ts: typeof window.turnstile,
        env: env,
        win: [window.screenX, window.screenY, window.outerHeight, window.innerHeight, window.devicePixelRatio]};
"""

def _cdp_turnstile_iframes(sb):
    """用 CDP 穿透 closed shadow root 找 Turnstile iframe (JS 看不到 closed shadow)。
    返回 [{src, box:[x,y,w,h]}] (视口 CSS 坐标); 失败返回 None。"""
    try:
        doc = sb.driver.execute_cdp_cmd("DOM.getDocument", {"depth": -1, "pierce": True})
    except Exception:
        return None
    out = []

    def walk(n):
        if n.get("nodeName") == "IFRAME":
            attrs = n.get("attributes") or []
            src = ""
            for i in range(0, len(attrs) - 1, 2):
                if attrs[i] == "src":
                    src = attrs[i + 1]
            if "cloudflare" in src or "challenge" in src:
                box = None
                try:
                    m = sb.driver.execute_cdp_cmd(
                        "DOM.getBoxModel", {"nodeId": n.get("nodeId")})["model"]["border"]
                    box = [round(m[0]), round(m[1]), round(m[2] - m[0]), round(m[5] - m[1])]
                except Exception:
                    pass
                out.append({"src": src[:110], "box": box,
                            "hasDoc": bool(n.get("contentDocument"))})
        for c in (n.get("children") or []):
            walk(c)
        for c in (n.get("shadowRoots") or []):
            walk(c)

    walk(doc.get("root", {}))
    return out


# ---------------- defaults (skill 调参项) ----------------
FIRST_WAIT = 8.0        # 首次点击前的等待秒数
CLICK_RETRY = 10.0      # 两次点击的基础间隔
CLICK_JITTER = 3.0      # 随机抖动, 避免点击节奏过于规律
XPAD = 30               # 组件左缘到复选框中心的像素偏移


def apply_timezone(sb, tz="Asia/Tokyo") -> None:
    """把浏览器时区对齐出口 IP (Tokyo), 避免 Turnstile 时区不一致判定。"""
    try:
        sb.driver.execute_cdp_cmd("Emulation.setTimezoneOverride", {"timezoneId": tz})
    except Exception:
        pass


# 广告插页 (google_vignette) 检测/关闭: 点击续期按钮后偶尔弹出, 顶部有 "Close"
# 注意: 取面积最小的 "Close" 元素 (父容器 textContent 也是 Close, 点父容器无效)
_AD_VIGNETTE_FIND_JS = """
function findCloseBtn() {
    var best = null, bestArea = 1e12;
    var els = document.querySelectorAll('div, span, button, a, [role="button"]');
    for (var i = 0; i < els.length; i++) {
        var e = els[i];
        if ((e.textContent || '').trim() === 'Close') {
            var r = e.getBoundingClientRect();
            if (r.width > 0 && r.height > 0 && r.top < 120) {
                var area = r.width * r.height;
                if (area < bestArea) { bestArea = area; best = e; }
            }
        }
    }
    return best;
}
"""

AD_VIGNETTE_DETECT_JS = _AD_VIGNETTE_FIND_JS + """
var href = location.href || '';
if (href.indexOf('google_vignette') >= 0) return true;
return findCloseBtn() !== null;
"""

AD_VIGNETTE_CLOSE_JS = _AD_VIGNETTE_FIND_JS + """
var btn = findCloseBtn();
if (btn) { btn.click(); return true; }
return false;
"""


# 广告插页 iframe 通常跨域 (googleads), 顶层 JS 看不到里面的 Close/Done;
# 用大尺寸覆盖视口的 iframe 判断插页是否还在
AD_VIGNETTE_BIG_IFRAME_JS = """
var ifr = document.querySelectorAll('iframe');
for (var i = 0; i < ifr.length; i++) {
    var s = (ifr[i].src || '');
    if (s.indexOf('challenges.cloudflare.com') >= 0) continue;
    var r = ifr[i].getBoundingClientRect();
    if (r.width >= window.innerWidth * 0.6 && r.height >= window.innerHeight * 0.6) return true;
}
return false;
"""


def is_ad_vignette(sb) -> bool:
    # 注意: 不用 URL 里的 #google_vignette 判断 (关闭后 hash 可能残留),
    # 以页面实际可见的 Close 元素或大尺寸广告 iframe 为准
    try:
        if js(sb, AD_VIGNETTE_DETECT_JS, False):
            return True
    except Exception:
        pass
    try:
        return bool(js(sb, AD_VIGNETTE_BIG_IFRAME_JS, False))
    except Exception:
        return False


def _close_ad_in_iframes(sb) -> bool:
    """切进广告 iframe 里点 Close / Done (跨域 iframe 只能用 WebDriver 切帧)。"""
    try:
        frames = sb.find_elements("iframe")
    except Exception:
        return False
    xpaths = [
        '//*[normalize-space(.)="Close"]',
        '//*[@aria-label="Close"]',
        '//*[normalize-space(.)="Done"]',
    ]
    for f in frames:
        try:
            sb.switch_to_frame(f)
        except Exception:
            try:
                sb.switch_to_default_content()
            except Exception:
                pass
            continue
        clicked = False
        for xp in xpaths:
            try:
                els = sb.find_elements(xp, by="xpath")
            except Exception:
                els = []
            for el in els:
                try:
                    if el.is_displayed():
                        el.click()
                        clicked = True
                        break
                except Exception:
                    pass
            if clicked:
                break
        try:
            sb.switch_to_default_content()
        except Exception:
            pass
        if clicked:
            return True
    return False


def close_ad_vignette(sb) -> bool:
    try:
        if js(sb, AD_VIGNETTE_CLOSE_JS, False):
            return True
    except Exception:
        pass
    return _close_ad_in_iframes(sb)


def wait_turnstile_present(sb, timeout=12, interval=1.0) -> bool:
    """Turnstile 脚本异步渲染, 轮询等待组件出现。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if js(sb, TURNSTILE_EXISTS_JS, False):
            return True
        time.sleep(interval)
    return False


def turnstile_token(sb) -> str:
    token = js(sb, TURNSTILE_TOKEN_JS, "")
    return token if isinstance(token, str) else ""


def _activate_window():
    """聚焦浏览器窗口, 保证合成点击落在页面里 (仅 X11 需要)。"""
    import shutil, subprocess
    if os.name == "nt" or not shutil.which("xdotool"):
        return
    for cls in ["chrome", "chromium", "Chromium", "Chrome", "google-chrome"]:
        try:
            r = subprocess.run(["xdotool", "search", "--onlyvisible", "--class", cls],
                               capture_output=True, text=True, timeout=3)
            wids = [w for w in r.stdout.strip().split("\n") if w.strip()]
            if wids:
                subprocess.run(["xdotool", "windowactivate", "--sync", wids[0]],
                               timeout=3, stderr=subprocess.DEVNULL)
                time.sleep(0.2)
                return
        except Exception:
            pass
    try:
        subprocess.run(["xdotool", "getactivewindow", "windowactivate"],
                       timeout=3, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def _windows_mouse_click(x: int, y: int) -> bool:
    try:
        import ctypes
        user32 = ctypes.windll.user32
        user32.SetCursorPos(int(x), int(y))
        time.sleep(0.08)
        user32.mouse_event(0x0002, 0, 0, 0, 0)   # LEFTDOWN
        time.sleep(0.03)
        user32.mouse_event(0x0004, 0, 0, 0, 0)   # LEFTUP
        return True
    except Exception:
        return False


def _os_click(x: int, y: int) -> bool:
    """OS 级真实鼠标点击, 对 Turnstile 最可靠; 返回是否真的发出点击。"""
    import shutil, subprocess
    if os.name == "nt":
        return _windows_mouse_click(x, y)
    if not shutil.which("xdotool"):
        return False
    _activate_window()
    try:
        subprocess.run(["xdotool", "mousemove", "--sync", str(int(x)), str(int(y))],
                       timeout=3, stderr=subprocess.DEVNULL)
        time.sleep(0.15)
        r = subprocess.run(["xdotool", "click", "1"], timeout=2, stderr=subprocess.DEVNULL)
        return r.returncode == 0
    except Exception:
        try:
            return os.system(f"xdotool mousemove {int(x)} {int(y)} click 1 2>/dev/null") == 0
        except Exception:
            return False


def _click_turnstile(sb, locate_timeout=10, xpad=XPAD) -> bool:
    """Tier 1: 视口坐标换算成屏幕坐标后 OS 级点击 (含 DPI 缩放校正)。"""
    coords = None
    errors = []
    deadline = time.time() + locate_timeout
    while time.time() < deadline:
        coords = js(sb, TS_COORDS_JS % xpad, None, errors)
        if coords:
            break
        time.sleep(1)
    if not coords:
        print("⚠️ 无法定位 Turnstile 坐标, 打印现场诊断:")
        diag_turnstile_dom(sb, errors)
        return False

    try:
        wi = js(sb, "return '' + (window.screenX || 0) + '|' + (window.screenY || 0) + '|' +"
                    " window.outerHeight + '|' + window.innerHeight + '|' +"
                    " (window.devicePixelRatio || 1);", "")
        parts = str(wi).split("|")
        sx, sy = int(parts[0] or 0), int(parts[1] or 0)
        bar = int(parts[2] or 800) - int(parts[3] or 768)   # 浏览器边框高度
        dpr = float(parts[4] or 1) or 1.0
        # screenX/Y 与 client 坐标同处 CSS 像素空间; 进程 DPI-unaware 时
        # SetCursorPos 也按逻辑坐标处理, 直接用 CSS 坐标相加即可。
        ax = int(coords["cx"]) + sx
        ay = int(coords["cy"]) + sy + bar
        print(f"🖱️ 底层点击 Turnstile ({ax}, {ay}) [dpr={dpr}]")
        _os_click(ax, ay)
        time.sleep(3)
        return True
    except Exception as e:
        print(f"⚠️ 底层点击失败: {e}")
        return False


def click_turnstile(sb, tier=0, locate_timeout=10, xpad=XPAD) -> bool:
    """单次点击尝试, 按 tier 轮换方式 (每轮只点一次, 不连点, 避免打断验证):
    0: driver.uc_gui_click_captcha() —— SeleniumBase 官方 UC 方案 (pyautogui 真实点击)
    1: sb.cdp.solve_captcha()        —— CDP 可信点击
    2: OS 级坐标点击 (Windows ctypes / Linux xdotool, 含 dpr 校正)
    3: sb.cdp.click_captcha()        —— 兜底
    返回是否真的发出了点击 (token 是否出现由外层轮询判断)。
    """
    drv = getattr(sb, "driver", None)
    cdp = getattr(sb, "cdp", None)

    if tier == 0:
        if drv is not None and hasattr(drv, "uc_gui_click_captcha"):
            try:
                print("🖱️ 调用 driver.uc_gui_click_captcha() ...")
                drv.uc_gui_click_captcha()
                return True
            except Exception as e:
                print(f"⚠️ uc_gui_click_captcha 出错: {e}")
        return False

    if tier == 1:
        if cdp is not None and hasattr(cdp, "solve_captcha"):
            try:
                print("🖱️ 调用 sb.cdp.solve_captcha() ...")
                cdp.solve_captcha()
                return True
            except Exception as e:
                print(f"⚠️ solve_captcha 出错: {e}")
        return False

    if tier == 2:
        if _click_turnstile(sb, locate_timeout=locate_timeout, xpad=xpad):
            return True
        return False

    if tier == 3:
        if cdp is not None and hasattr(cdp, "click_captcha"):
            try:
                print("🖱️ 调用 sb.cdp.click_captcha() ...")
                cdp.click_captcha()
                return True
            except Exception as e:
                print(f"⚠️ click_captcha 出错: {e}")
        return False
    return False


def solve_turnstile(sb, timeout=120, tag="Turnstile", first_wait=FIRST_WAIT,
                    click_retry=CLICK_RETRY, click_jitter=CLICK_JITTER, xpad=XPAD) -> bool:
    """轮询 token; 每轮最多点一次, 轮换 4 种点击方式; 点击后等满一轮看 token。
    组件不可见 (invisible/managed 模式) 时不点击, 只等 token 自动出现。
    """
    if turnstile_token(sb):
        return True

    deadline = time.time() + timeout
    next_click = time.time() + first_wait
    clicks = 0
    attempts = 0
    while time.time() < deadline:
        if turnstile_token(sb):
            print(f"✅ {tag}已通过(已获取 token)")
            return True
        if time.time() >= next_click:
            clicks += 1
            apply_timezone(sb)  # 时区覆盖可能在点击/重连后丢失, 每轮重设
            st = js(sb, TURNSTILE_STATE_JS, {}) or {}
            print(f"🔎 第 {clicks} 轮状态: present={st.get('present')} iframe={st.get('iframe')} "
                  f"wrap={st.get('wrapRect')} box={st.get('box')} token={st.get('token')} "
                  f"ts={st.get('ts')} win={st.get('win')} env={st.get('env')}")
            cdp_ifr = _cdp_turnstile_iframes(sb)
            if cdp_ifr is not None:
                print(f"🔎 CDP 穿透 iframe: {cdp_ifr}")
            if st.get("present") or st.get("iframe"):
                tier = attempts % 4
                attempts += 1
                print(f"🖱️ 第 {clicks} 次点击 Turnstile 验证框 (方式 {tier + 1}/4)...")
                click_turnstile(sb, tier=tier, xpad=xpad)
                try:
                    sb.save_screenshot("turnstile_debug.png")
                    time.sleep(1.5)
                    sb.save_screenshot("turnstile_after.png")
                except Exception:
                    pass
            else:
                print(f"⏳ {tag}组件尚未渲染, 不点击, 等待 token...")
            next_click = time.time() + click_retry + random.uniform(0, click_jitter)
        time.sleep(2)
    ok = bool(turnstile_token(sb))
    print(f"{'✅' if ok else '❌'} {tag}{'已通过' if ok else '未通过'}")
    return ok


def handle_turnstile(sb, timeout=120, tag="Turnstile") -> bool:
    print("🛡️ 处理 Turnstile 验证...")
    return solve_turnstile(sb, timeout=timeout, tag=tag, first_wait=FIRST_WAIT)
# 获取当前出口ip
def get_current_ip(proxy_server: str = "") -> str:
    proxies = None
    if proxy_server:
        proxies = {"http": proxy_server, "https": proxy_server}
    response = requests.get("https://api.ip.sb/ip", proxies=proxies, timeout=15)
    response.raise_for_status()
    return response.text.strip()

# 时间格式化
def format_countdown(countdown_str: str) -> str:
    try:
        h, m, _ = countdown_str.split(':')
        h = int(h)
        m = int(m)
        if h > 0:
            return f"{h}h{m}min"
        else:
            return f"{m}min"
    except:
        return countdown_str

# 归一化日期为 YYYY/MM/DD
def normalize_date(date_str: str) -> str:
    parts = date_str.split('/')
    if len(parts) == 3:
        if len(parts[2]) == 4:   # MM/DD/YYYY
            return f"{parts[2]}/{int(parts[0]):02d}/{int(parts[1]):02d}"
        if len(parts[0]) == 4:   # YYYY/MM/DD
            return f"{parts[0]}/{int(parts[1]):02d}/{int(parts[2]):02d}"
    return date_str

DATE_RE = r"(\d{4}/\d{1,2}/\d{1,2}|\d{1,2}/\d{1,2}/\d{4})"

# 获取过期日期
DATE_RE = r"(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d{2}-\d{2})"
def extract_expiry_date(page_source: str) -> str:
    patterns = [
        r"[Ee]xpires\s*[:\-]?\s*" + DATE_RE,   # 优先匹配包含 "Expires" 的
        DATE_RE,                                # 兜底匹配
    ]
    
    for pattern in patterns:
        match = re.search(pattern, page_source)
        if match:
            # match.group(1) 现在能准确拿到完整的日期字符串
            return normalize_date(match.group(1))
            
    return None

# 优先从 DOM 的 st-meta 元素提取到期日期 (不依赖页面语言)
def get_expiry_from_dom(sb) -> str:
    for selector in ['span.st-meta', '.st-meta', '[class*="st-meta"]']:
        try:
            if sb.is_element_present(selector):
                match = re.search(DATE_RE, sb.get_text(selector))
                if match:
                    return normalize_date(match.group(1))
        except Exception:
            pass
    return None

SCRIPT_VERSION = "2026-12-24-swiftshader-tz-v2"


# 主流程
def main():
    print("#" * 25)
    print("   Bot-hosting 自动续期")
    print(f"   version: {SCRIPT_VERSION}")
    print("#" * 25)

    IS_PROXY = os.environ.get("IS_PROXY", "false").lower() == "true"
    PROXY_SERVER = os.environ.get("PROXY_SERVER", "").strip() or "http://127.0.0.1:1080"
    HEADLESS = os.environ.get("HEADLESS", "false").lower() == "true" 

    sb_kwargs = {"uc": True, "headless": HEADLESS, "locale_code": "en-US"}
    chrome_args = []

    if IS_PROXY:
        print(f"🔗 挂载代理: {PROXY_SERVER}")
        sb_kwargs["proxy"] = PROXY_SERVER
        # 代理场景下禁止 WebRTC 走直连 UDP, 避免真实 IP 泄露与出口 IP 不一致
        chrome_args.append("--force-webrtc-ip-handling-policy=disable_non_proxied_udp")
    else:
        print("🍭 未使用代理，直连访问")

    if os.name != "nt":
        # Linux/Xvfb 无 GPU: 默认 WebGL 为 none, 是 Turnstile 判定机器人的强信号。
        # 用 SwiftShader 软件渲染提供 WebGL (Chrome 132+ 还需 --enable-unsafe-swiftshader)。
        sb_kwargs["swiftshader"] = True
        chrome_args.append("--enable-unsafe-swiftshader")

    if chrome_args:
        sb_kwargs["chromium_arg"] = chrome_args

    with SB(**sb_kwargs) as sb:
        try:
            ip = get_current_ip(PROXY_SERVER if IS_PROXY else "")
            print(f"📍 当前出口IP: {ip}")
        except Exception as e:
            print(f"⚠️ 获取出口 IP 失败: {e}")

        login_ok = False

        # 账号密码登录（密码不过期，唯一登录方式；整段兜异常，失败只标记 login_ok=False 走统一失败通知）
        if EMAIL and PASSWORD:
            print("🚀 启动浏览器...")
            try:
                print(f"🌐 访问 {BASE_URL}/login")
                sb.open(f"{BASE_URL}/login")
                sb.wait_for_ready_state_complete()
                apply_timezone(sb)
                sb.sleep(5)
                sb.click('button[type="submit"]') # 点击 Continue with email 按钮
                sb.sleep(15)  # 等待页面加载
                print(f"📧 填写邮箱...")
                sb.input('input[type="email"]', EMAIL)
                sb.sleep(3)
                print(f"🔑 填写密码...")
                sb.input('input[type="password"]', PASSWORD)
                sb.sleep(6)

                if wait_turnstile_present(sb):
                    if not handle_turnstile(sb):
                        print("❌ 登录界面的 Turnstile 验证失败, 打印现场诊断:")
                        try:
                            diag_turnstile_dom(sb)
                        except Exception:
                            pass
                        try:
                            sb.save_screenshot("turnstile_failed.png")
                            print("📸 已保存失败截图: turnstile_failed.png")
                        except Exception:
                            pass
                else:
                    print("ℹ️ 未检测到 Turnstile")
                sb.sleep(1)
                sb.click('button[type="submit"]') # 点击登录按钮
                print("🖱️ 提交登录按钮")
                sb.sleep(6)  # 等待页面加载
                sb.wait_for_ready_state_complete()
                sb.open(f"{BASE_URL}/dash/billings")
                sb.wait_for_ready_state_complete()
                apply_timezone(sb)
                sb.sleep(3)
                current_url = sb.get_current_url()
                current_title = sb.get_title()
                print(f"📝 当前URL: {current_url}, Title: {current_title}")

                if "/dash/billings" in current_url and "/login" not in current_url and "error=" not in current_url:
                    login_ok = True
                    print("✅ Password 登录成功,当前已到达账单页")
                else:
                    print(f"❌ Password 登录后仍未到达账单页，当前URL: {current_url}")
            except Exception as e:
                    print(f"❌ Password 登录过程异常: {type(e).__name__}: {str(e)[:150]}")

        if not login_ok:
            send_telegram_message(format_notification("❌ 登录失败", error="Password 登录失败"))
            return

        # 提取当前到期日期
        sb.sleep(3)
        try:
            page_source = sb.get_page_text() + "\n" + sb.get_page_source()
        except Exception:
            page_source = sb.get_page_source()
        current_expiry = get_expiry_from_dom(sb) or extract_expiry_date(page_source)
        if current_expiry:
            print(f"📅 当前到期日期: {current_expiry}")
        else:
            print("⚠️ 未能提取当前到期日期")

        # 寻找外部续期按钮
        outer_renew_selector = None
        countdown_text = None
        possible_selectors = [
            'type:button("Renew free plan")',
            'button:contains("Renew free plan")',
            '[class*="btn btn-primary btn-sm"]',
        ]

        for selector in possible_selectors:
            try:
                if sb.is_element_visible(selector):
                    button_text = sb.get_text(selector)
                    # "Renew in HH:MM:SS" / "Renewal cooldown HH:MM:SS" 都表示冷却中, 时间为距可续期的剩余时长
                    match = re.search(r"(?:Renew in|Renewal cooldown)\s+(\d{1,2}:\d{2}:\d{2})", button_text, re.I)
                    if match:
                        countdown_text = match.group(1)
                        print(f"⏳ 续期冷却中, 未到续期时间: '{button_text}'")
                        break
                    elif "Renew" in button_text:
                        outer_renew_selector = selector
                        print(f"✅ 续期按钮可用: '{button_text}'")
                        break
            except Exception as e:
                pass

        # 点击外部续期按钮等待弹窗
        if outer_renew_selector:
            print("🔄 点击外部续期按钮，等待验证窗口...")
            try:
                sb.sleep(2)
                sb.click(outer_renew_selector)
                sb.sleep(5)
                print("🔄 刷新页面清除可能的广告插页...")
                sb.refresh()
                sb.wait_for_ready_state_complete()
                sb.sleep(3)
                print("🔄 重新点击外部续期按钮, 等待验证窗口...")
                sb.click(outer_renew_selector)
                sb.sleep(15)  # 等待模态框加载，可能因网络因素加载慢
            except Exception as e:
                print(f"❌ 点击外部按钮失败: {e}")
                send_telegram_message(format_notification("❌ 续期失败", error="点击外部续期按钮出错"))
                return

            # 点击续期按钮后偶尔弹出广告插页 (google_vignette): 先点 Close,
            # 关不掉就刷新页面并重新点击续期按钮
            for _ in range(3):
                if not is_ad_vignette(sb):
                    break
                print("🖼️ 检测到广告插页 (google_vignette), 尝试点击 Close 关闭...")
                clicked_close = close_ad_vignette(sb)
                sb.sleep(2)
                if clicked_close and not is_ad_vignette(sb):
                    print("✅ 广告插页已关闭")
                    break
                print("🔄 关闭失败, 刷新页面并重新点击续期按钮...")
                try:
                    sb.refresh()
                    sb.wait_for_ready_state_complete()
                except Exception:
                    pass
                sb.sleep(3)
                try:
                    sb.click(outer_renew_selector)
                    sb.sleep(10)
                except Exception as e:
                    print(f"⚠️ 重新点击续期按钮失败: {e}")

            # 有时会先弹出 "Ads keep the free plan free" 提示框, 需先点
            # "Continue with the free plan" 才能进入续期弹窗 (有时不弹, 直接进弹窗)
            continue_selectors = [
                'button:contains("Continue with the free plan")',
                'div[role="dialog"] button.btn-ghost:contains("Continue with the free plan")',
                'xpath://button[contains(normalize-space(.), "Continue with the free plan")]',
            ]
            for _ in range(15):
                clicked = False
                for sel in continue_selectors:
                    try:
                        if sb.is_element_visible(sel):
                            sb.click(sel)
                            clicked = True
                            print("🖱️ 已点击 'Continue with the free plan' 按钮, 等待续期弹窗...")
                            sb.sleep(6)
                            break
                    except Exception:
                        pass
                if clicked:
                    break
                if js(sb, TURNSTILE_EXISTS_JS, False):
                    break
                sb.sleep(1)

            # 处理弹窗中的 Turnstile —— 与登录界面同一套 solve_turnstile 逻辑
            turnstile_passed = True  # 未检测到 Turnstile 时视为无需验证
            if wait_turnstile_present(sb, timeout=30):
                turnstile_passed = handle_turnstile(sb, timeout=120)
            else:
                print("ℹ️ 弹窗内未检测到 Turnstile (30s), 可能无需验证")

            if not turnstile_passed:
                print("❌ Turnstile 验证最终未通过, 打印现场诊断:")
                try:
                    diag_turnstile_dom(sb)
                except Exception:
                    pass
                try:
                    sb.save_screenshot("turnstile_failed.png")
                    print("📸 已保存失败截图: turnstile_failed.png")
                except Exception:
                    pass
                print("❌ Turnstile 验证最终未通过，脚本退出")
                send_telegram_message(format_notification("❌ 续期失败", error="Turnstile 验证未通过"))
                return

            # 点击续期按钮
            print("⏳ 等待续期按钮可用并点击...")
            time.sleep(5) 

            modal_button_clicked = False
            try:
                selector = 'div[role="dialog"] button.btn-primary' 
                sb.click(selector, timeout=8)
                modal_button_clicked = True
                print("✅ 已点击续期按钮")
            except Exception as e:
                print(f"续期按钮点击失败: {e}")

            sb.sleep(5)
            sb.refresh()
            print("⏳ 等待新的过期时间...")
            sb.wait_for_ready_state_complete()
            sb.sleep(3)

            # 提取新的到期日期和倒计时
            try:
                new_page_text = sb.get_page_text() + "\n" + sb.get_page_source()
            except Exception:
                new_page_text = sb.get_page_source()
            new_expiry = get_expiry_from_dom(sb) or extract_expiry_date(new_page_text)
            new_match = re.search(r"(?:Renewal cooldown|Renew in)\s+(\d{1,2}:\d{2}:\d{2})", new_page_text)
            if new_match:
                new_countdown = new_match.group(1)
                print(f"✅ 续期成功！新的倒计时: {new_countdown}")
                if new_expiry:
                    print(f"📅 新的到期日期: {new_expiry}")
                send_telegram_message(
                    format_notification(
                        "✅ 续期成功",
                        extra=f"⏱️ 可续期时间: {format_countdown(new_countdown)}后",
                        expiry_date=new_expiry or "（未获取到）"
                    )
                )
            else:
                if new_expiry and new_expiry != current_expiry:
                    print(f"✅ 续期成功，到期日期已更新为: {new_expiry}")
                    send_telegram_message(
                        format_notification(
                            "✅ 续期成功",
                            extra="到期日期已更新",
                            expiry_date=new_expiry
                        )
                    )
                else:
                    print("⚠️ 续期结果未知，到期日期未变化，请手动检查")
                    send_telegram_message(
                        format_notification(
                            "⚠️ 续期可能未成功",
                            extra="请登录后台检查",
                            expiry_date=current_expiry or "（未获取到）"
                        )
                    )

        else:
            if countdown_text:
                friendly = format_countdown(countdown_text)
                print(f"⏳ 未到续期时间，倒计时: {countdown_text} ({friendly})")
                send_telegram_message(
                    format_notification(
                        "⏳ 未到续期时间",
                        extra=f"⏱️ 可续期时间: {friendly}后",
                        expiry_date=current_expiry or "（未获取到）"
                    )
                )
            else:
                print("ℹ️ 未找到续期按钮或倒计时，状态未知")
                send_telegram_message(
                    format_notification(
                        "ℹ️ 无需续期",
                        extra="当前状态未知，请手动检查",
                        expiry_date=current_expiry or "（未获取到）"
                    )
                )

        print("🏁 脚本执行完毕")

if __name__ == "__main__":
    main()
