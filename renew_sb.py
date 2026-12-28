"""KataBump auto-renew, SeleniumBase UC + CDP mode edition.

Replaces the Playwright/CDP-click version: UC mode disconnects WebDriver
and solve_captcha() clicks the Turnstile checkbox at OS level (PyAutoGUI),
which is a much cleaner signal than CDP Input.dispatchMouseEvent.

Env:
  USERS_JSON    [{"username": "...", "password": "..."}, ...]  (required)
  COOKIES_JSON  optional session cookies to skip the login Turnstile:
                [{"username": "...", "cookies": [{"name": "...",
                  "value": "...", "domain": "dashboard.katabump.com",
                  "path": "/"}]}]
  PROBE_ONLY    "1" = only test whether Turnstile gives a token on the
                login page, no credentials are entered.
  TG_BOT_TOKEN / TG_CHAT_ID   optional Telegram notification.

Exit code is 1 if any account fails, so the workflow goes red instead
of pretending success.
"""

import json
import os
import re
import sys
import time

LOGIN_URL = "https://dashboard.katabump.com/auth/login"
DASH_URL = "https://dashboard.katabump.com/"
SHOT_DIR = "screenshots"

EMAIL_SEL = 'input[type="email"], input[name="email"], #email'
PASS_SEL = 'input[type="password"]'
SUBMIT_SEL = "button#submit, button[type='submit']"


def log(*args):
    print(*args, flush=True)


def mask(value):
    if value and len(value) > 2:
        print(f"::add-mask::{value}", flush=True)


def token_len(sb):
    """Longest cf-turnstile-response value on the page, -1 if none."""
    try:
        n = sb.evaluate(
            "(()=>{let m=-1;document.querySelectorAll("
            "'input[name=\"cf-turnstile-response\"]').forEach("
            "e=>{m=Math.max(m,e.value.length)});return m})()"
        )
        return int(n) if n is not None else -1
    except Exception:
        return -1


def wait_token(sb, seconds=15):
    for i in range(seconds):
        n = token_len(sb)
        log(f"   token_len={n} ({i + 1}s)")
        if n > 20:
            return True
        sb.sleep(1)
    return False


def solve_turnstile(sb, label):
    """One fresh challenge per attempt; never re-click a failed one."""
    for attempt in range(1, 4):
        if token_len(sb) > 20:
            log(f"   [{label}] token already present")
            return True
        log(f"   [{label}] solve_captcha attempt {attempt}/3")
        try:
            sb.solve_captcha()
        except Exception as e:
            log(f"   [{label}] solve_captcha error: {e}")
        if wait_token(sb, 15):
            log(f"   [{label}] Turnstile OK")
            return True
        log(f"   [{label}] no token, reloading for a fresh challenge")
        try:
            sb.reload()
        except Exception:
            pass
        sb.sleep(3)
    log(f"   [{label}] Turnstile FAILED after 3 attempts")
    return False


def body_text(sb):
    try:
        return sb.get_text("body") or ""
    except Exception:
        return ""


def screenshot(sb, name):
    try:
        os.makedirs(SHOT_DIR, exist_ok=True)
        sb.save_screenshot(os.path.join(SHOT_DIR, name))
    except Exception as e:
        log(f"   screenshot failed: {e}")


def try_cookie_login(sb, cookies):
    """Inject session cookies via CDP before activating CDP mode.
    Returns True if the dashboard loads already logged in."""
    if not cookies:
        return False
    try:
        sb.open(DASH_URL)
        sb.sleep(2)
        clean = []
        for c in cookies:
            item = {
                "name": c["name"],
                "value": c["value"],
                "domain": c.get("domain", "dashboard.katabump.com"),
                "path": c.get("path", "/"),
            }
            if c.get("expires"):
                item["expires"] = c["expires"]
            clean.append(item)
        sb.driver.execute_cdp_cmd("Network.setCookies", {"cookies": clean})
        log(f"   injected {len(clean)} cookies, checking session...")
        sb.activate_cdp_mode(DASH_URL)
        sb.sleep(3)
        if "auth/login" not in sb.get_current_url():
            log("   cookie session valid, skipping login")
            return True
        log("   cookie session expired, falling back to password login")
    except Exception as e:
        log(f"   cookie login error ({e}), falling back to password login")
    return False


def login(sb, user):
    for round_no in range(1, 3):
        log(f"   login round {round_no}/2")
        sb.activate_cdp_mode(LOGIN_URL)
        sb.sleep(3)
        try:
            sb.wait_for_element_visible(EMAIL_SEL, timeout=15)
        except Exception:
            log(f"   email field not visible, url={sb.get_current_url()}")
            continue
        sb.type(EMAIL_SEL, user["username"])
        sb.type(PASS_SEL, user["password"])
        sb.sleep(1)
        if not solve_turnstile(sb, "login"):
            continue  # do NOT submit without a token
        sb.click(SUBMIT_SEL)
        sb.sleep(4)
        url = sb.get_current_url()
        text = body_text(sb)
        log(f"   after submit url={url}")
        if "Incorrect password" in text:
            log("   ERROR: incorrect password or no account")
            return False
        if "error=captcha" in url:
            log("   server rejected captcha, retrying fresh")
            continue
        if "auth/login" not in url:
            log("   login OK")
            return True
        # Still on login page: maybe it needs a moment, or captcha again
        sb.sleep(3)
        if "auth/login" not in sb.get_current_url():
            log("   login OK (slow redirect)")
            return True
        log("   still on login page, retrying")
    return False


def renew(sb):
    """Returns 'renewed', 'not_yet', or 'failed'."""
    # Dashboard home -> server page via the "See" link
    try:
        sb.wait_for_element_visible('a:contains("See")', timeout=15)
        sb.click('a:contains("See")')
        sb.sleep(3)
    except Exception:
        log(f"   'See' link not found, url={sb.get_current_url()}")
        return "failed"

    for attempt in range(1, 7):
        text = body_text(sb)
        if "can't renew your server yet" in text or "renew-error" in sb.get_current_url():
            m = re.search(r"as of\s+([^\(\n\r]+)", text, re.I)
            log(f"   not yet renewable, next window: {m.group(1).strip() if m else 'unknown'}")
            return "not_yet"

        if not sb.is_element_visible('button:contains("Renew")'):
            log("   Renew button not visible")
            sb.sleep(2)
            if not sb.is_element_visible('button:contains("Renew")'):
                return "failed"

        log(f"   renew attempt {attempt}/6: clicking Renew")
        sb.click('button:contains("Renew")')
        sb.sleep(2)

        if sb.is_element_visible("#renew-modal"):
            # Modal may contain its own Turnstile
            if token_len(sb) >= 0 and token_len(sb) <= 20:
                if not solve_turnstile(sb, "renew-modal"):
                    sb.reload()
                    sb.sleep(3)
                    continue
            log("   clicking confirm Renew in modal")
            try:
                sb.click('#renew-modal button:contains("Renew")')
            except Exception as e:
                log(f"   confirm click error: {e}")
                sb.reload()
                sb.sleep(3)
                continue
        sb.sleep(4)

        text = body_text(sb)
        if "can't renew your server yet" in text or "renew-error" in sb.get_current_url():
            m = re.search(r"as of\s+([^\(\n\r]+)", text, re.I)
            log(f"   not yet renewable, next window: {m.group(1).strip() if m else 'unknown'}")
            return "not_yet"
        if "complete the captcha" in text.lower():
            log("   captcha error after confirm, reloading and retrying")
            sb.reload()
            sb.sleep(3)
            continue
        if not sb.is_element_visible("#renew-modal"):
            log("   modal closed -> renewed")
            return "renewed"
        log("   modal still open, reloading and retrying")
        sb.reload()
        sb.sleep(3)
    return "failed"


def send_telegram(message, image=None):
    token = os.environ.get("TG_BOT_TOKEN")
    chat = os.environ.get("TG_CHAT_ID")
    if not token or not chat:
        return
    try:
        import requests

        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat, "text": message},
            timeout=15,
        )
        if image and os.path.exists(image):
            with open(image, "rb") as f:
                requests.post(
                    f"https://api.telegram.org/bot{token}/sendPhoto",
                    data={"chat_id": chat},
                    files={"photo": f},
                    timeout=30,
                )
    except Exception as e:
        log(f"telegram failed: {e}")


def probe():
    from seleniumbase import SB

    log("PROBE_ONLY: testing Turnstile token on login page, no credentials")
    with SB(uc=True, test=True, locale="en") as sb:
        sb.activate_cdp_mode(LOGIN_URL)
        sb.sleep(3)
        log(f"url={sb.get_current_url()} title={sb.get_title()}")
        ok = solve_turnstile(sb, "probe")
        screenshot(sb, "probe.png")
        log("PROBE RESULT:", "TOKEN OK" if ok else "TOKEN FAILED")
        return 0 if ok else 1


def main():
    if os.environ.get("PROBE_ONLY") == "1":
        return probe()

    raw = os.environ.get("USERS_JSON", "")
    try:
        users = json.loads(raw)
        if isinstance(users, dict):
            users = users.get("users", [])
    except Exception as e:
        log(f"USERS_JSON parse error: {e}")
        return 1
    if not users:
        log("USERS_JSON is empty")
        return 1

    cookies_by_user = {}
    raw_cookies = os.environ.get("COOKIES_JSON", "")
    if raw_cookies:
        try:
            for entry in json.loads(raw_cookies):
                cookies_by_user[entry["username"]] = entry.get("cookies", [])
        except Exception as e:
            log(f"COOKIES_JSON parse error (ignored): {e}")

    from seleniumbase import SB

    results = []
    for i, user in enumerate(users, 1):
        mask(user.get("username", ""))
        mask(user.get("password", ""))
        log(f"\n=== account {i}/{len(users)} ===")
        outcome = "failed"
        try:
            # Fresh browser per account: no session/profile cross-talk
            with SB(uc=True, test=True, locale="en") as sb:
                logged_in = try_cookie_login(
                    sb, cookies_by_user.get(user["username"])
                )
                if not logged_in:
                    logged_in = login(sb, user)
                if logged_in:
                    outcome = renew(sb)
                screenshot(sb, f"user_{i}_{outcome}.png")
        except Exception as e:
            log(f"account {i} exception: {e}")
        log(f"=== account {i} result: {outcome} ===")
        results.append(outcome)
        send_telegram(
            f"KataBump renew account {i}: {outcome}",
            os.path.join(SHOT_DIR, f"user_{i}_{outcome}.png"),
        )
        if i < len(users):
            time.sleep(5)

    log(f"\nsummary: {results}")
    return 0 if all(r in ("renewed", "not_yet") for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
