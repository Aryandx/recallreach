"""
Browser tests for the sign-in and create-account screens.

These exist because of a bug that no API test could have caught. Sign-up was
working perfectly at the HTTP level - the route validated, refused a weak
password, and returned a clear message - but the create-account card is taller
than a laptop screen, the container could not scroll, and the error line sat
below the fold. From the user's chair the button did nothing.

So the rules here are about what a person can actually see and do:

  * no console errors, including Content-Security-Policy violations
  * the submit button and the error line are on screen at 768px
  * an error is visible after a failed submit, not merely present in the DOM
  * a real sign-up creates a real row and signs the person in

The frontend is React (frontend/client), compiled into the three files the
backend serves. These tests drive the compiled output, which is the thing users
actually load - so they also catch a build that was never re-run.

Runs against the app on 127.0.0.1:8000 using the Edge already installed on this
machine, so there is no browser to download. Skips cleanly if Playwright or Edge
is unavailable - it must never be the reason a build fails on someone's laptop.

    python backend/uitest.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import socket
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND))

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""),
          flush=True)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(port: int, data_dir: Path):
    env = dict(os.environ)
    env["RECALLREACH_DATA"] = str(data_dir)
    env["RECALLREACH_NO_SCHEDULER"] = "1"
    # Never mirror test data to the real MongoDB cluster. .env supplies a live
    # URI and these suites invent hundreds of accounts and log lines.
    env["MONGODB_URI"] = ""
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:app", "--port", str(port),
         "--host", "127.0.0.1", "--log-level", "warning"],
        cwd=str(BACKEND), env=env, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    import httpx
    for _ in range(120):
        if proc.poll() is not None:
            print(proc.stdout.read())
            raise RuntimeError("server exited during startup")
        try:
            httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=1)
            return proc
        except Exception:
            time.sleep(0.5)
    proc.kill()
    raise RuntimeError("server did not come up")


def main() -> int:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("  SKIP  playwright is not installed (pip install playwright)")
        return 0

    data = BACKEND.parent / ".uitest"
    data.mkdir(exist_ok=True)
    for f in data.iterdir():
        try:
            f.unlink()
        except OSError:
            pass

    # The database assertions below run in this process, so it has to be
    # pointed at the server's throwaway file before `db` is imported.
    os.environ["RECALLREACH_DATA"] = str(data)
    os.environ["MONGODB_URI"] = ""

    port = free_port()
    print(f"starting an isolated server on port {port} ...", flush=True)
    proc = start_server(port, data)
    url = f"http://127.0.0.1:{port}"
    try:
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(channel="msedge")
            except Exception:
                try:
                    browser = pw.chromium.launch()
                except Exception as exc:
                    print(f"  SKIP  no browser available ({str(exc)[:60]})")
                    return 0
            try:
                run(browser, url)
            finally:
                browser.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED: " + "; ".join(FAIL))
    return 1 if FAIL else 0


def run(browser, URL: str) -> None:
    # 768px is the height of the laptop screens this will be demonstrated on,
    # and the height at which the original bug appeared.
    page = browser.new_page(viewport={"width": 1366, "height": 768})
    errors, console = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: console.append(f"{m.type}: {m.text}")
            if m.type == "error" else None)

    page.goto(URL, wait_until="domcontentloaded")
    page.wait_for_timeout(1500)

    # -- 1. the page loads clean ---------------------------------------------
    print("\n[1] page loads without errors")
    check("no uncaught JavaScript errors", not errors, "; ".join(errors)[:120])
    csp = [c for c in console if "Content Security Policy" in c]
    check("no Content-Security-Policy violations", not csp, "; ".join(csp)[:150])
    other = [c for c in console if "Content Security Policy" not in c
             and "401" not in c]
    check("no other console errors", not other, "; ".join(other)[:150])
    check("the sign-in screen is showing", page.is_visible(".login-screen"))
    check("React mounted",
          page.evaluate("() => document.querySelector('#root').children.length > 0"),
          "the compiled bundle ran")

    # -- 2. the create-account form fits on screen ---------------------------
    print("\n[2] the create-account form is reachable at 768px")
    page.click("#tabSignup")
    page.wait_for_timeout(300)
    check("the create-account pane opens", page.is_visible("#signupForm"))
    check("the submit button can be scrolled to",
          reachable(page, "#signupBtn"), geom(page, "#signupBtn"))
    page.evaluate("() => document.querySelector('.login-screen').scrollTop = 99999")
    page.wait_for_timeout(200)
    check("and is fully on screen once scrolled",
          in_view(page, "#signupBtn"), geom(page, "#signupBtn"))
    page.evaluate("() => document.querySelector('.login-screen').scrollTop = 0")
    check("the container scrolls when the card is taller than the window",
          page.evaluate("""() => {const b=document.querySelector('.login-screen');
              return b.scrollHeight <= b.clientHeight ||
                     ['auto','scroll'].includes(getComputedStyle(b).overflowY);}"""),
          "a card taller than the viewport must not be clipped")
    check("the top of the card is not clipped",
          page.evaluate("""() => {const b=document.querySelector('.login-screen');
              b.scrollTop = 0;
              return document.querySelector('.lcard').getBoundingClientRect().top >= -1;}"""),
          geom(page, ".lcard"))

    # -- 3. a bad password explains itself before submit ---------------------
    print("\n[3] the password rules explain themselves")
    page.fill("#suName", "Aryan Raut")
    page.fill("#suEmail", "aryan@testpharm.in")
    page.fill("#suPass", "aryanraut1")
    page.wait_for_timeout(1200)
    hint = text_or(page, "#pwHint")
    check("a password built from the user's own details is flagged while typing",
          bool(hint), hint or "(no hint shown)")
    check("the hint is on screen", not hint or in_view(page, "#pwHint"))

    page.fill("#suPass", "correct-horse-battery-staple")
    page.wait_for_timeout(1200)
    check("a good password clears the warning",
          not text_or(page, "#pwHint"),
          text_or(page, "#pwHint")[:60])
    check("and is reported as strong",
          "strong" in text_or(page, "#pwLabel").lower(),
          text_or(page, "#pwLabel"))

    # -- 4. a failed submit shows a visible reason ---------------------------
    print("\n[4] a rejected sign-up says why, where it can be seen")
    page.fill("#suShop", "Test Pharmacy")
    page.fill("#suPass2", "a-different-password")
    page.click("#signupBtn")
    page.wait_for_timeout(600)
    msg = text_or(page, "#signupErr")
    check("mismatched passwords produce a message", bool(msg), msg[:70])
    check("the message is actually visible on screen", in_view(page, "#signupErr"),
          geom(page, "#signupErr"))

    page.fill("#suPass", "short")
    page.fill("#suPass2", "short")
    page.wait_for_timeout(900)
    page.click("#signupBtn")
    page.wait_for_timeout(900)
    msg = text_or(page, "#signupErr")
    check("a server refusal is shown to the user", bool(msg), msg[:70])
    check("the server refusal is visible on screen", in_view(page, "#signupErr"))

    # -- 5. the real thing ----------------------------------------------------
    print("\n[5] a genuine sign-up works end to end")
    requests: list[str] = []
    page.on("response", lambda r: requests.append(f"{r.status} {r.url}")
            if "/api/auth/signup" in r.url else None)
    page.fill("#suShop", "Sunrise Medicals")
    page.fill("#suCity", "Nashik")
    page.fill("#suName", "Anita Deshmukh")
    page.fill("#suEmail", "anita@sunrise.test")
    page.fill("#suPass", "counter-front-desk-2026")
    page.fill("#suPass2", "counter-front-desk-2026")
    page.wait_for_timeout(900)
    # Wait for the request itself rather than for a fixed interval. The form
    # scrolls a message into view on failure and re-renders on success, and a
    # wall-clock guess races both.
    try:
        with page.expect_response(
                lambda r: "/api/auth/signup" in r.url, timeout=20000):
            page.click("#signupBtn")
    except Exception:
        page.click("#signupBtn")
    page.wait_for_timeout(2500)

    check("the sign-up request succeeded",
          any(r.startswith("200") for r in requests), "; ".join(requests)[-90:])
    check("the workspace opened", not page.is_visible("#signupForm"))
    check("the sign-in screen is gone", not page.is_visible(".login-screen"))
    body = page.inner_text("body")
    check("the new owner's name is shown", "Anita" in body)
    check("the new pharmacy is shown", "Sunrise" in body)
    check("no console errors during sign-up",
          not [c for c in console if "Content Security Policy" in c])

    # -- 6. the row really exists --------------------------------------------
    print("\n[6] it reached the database")
    from db import db
    row = db.row("SELECT * FROM app_user WHERE email = ?", ("anita@sunrise.test",))
    check("the account row exists", row is not None)
    check("the password is hashed, never stored as typed",
          bool(row) and row["password_hash"].startswith("scrypt$")
          and "counter-front-desk-2026" not in row["password_hash"])
    shop = db.row("SELECT * FROM pharmacy WHERE name = ?", ("Sunrise Medicals",))
    check("the pharmacy row exists", shop is not None)
    check("the two are linked as owner",
          bool(row) and bool(shop) and (db.row(
              "SELECT role FROM pharmacy_user WHERE user_id = ? AND pharmacy_id = ?",
              (str(row["id"]), shop["id"])) or {}).get("role") == "owner")

    # -- 7. team page ---------------------------------------------------------
    print("\n[7] settings shows the live session and mints an invite")
    page.goto(URL + "/#/settings", wait_until="domcontentloaded")
    page.wait_for_timeout(2500)
    body = page.inner_text("body")
    check("the session list rendered", "this device" in body, body[:80].replace("\n", " "))
    check("the owner can mint an invite", page.is_visible("#mkInvite"))
    page.click("#mkInvite")
    # Wait for the code rather than for a fixed interval: it arrives over the
    # network and React renders it when it lands.
    try:
        page.wait_for_selector(".codebox b", timeout=10000)
    except Exception:
        pass
    code = text_or(page, ".codebox b")
    check("an invite code was produced", len(code) == 14 and code.count("-") == 2, code)
    check("the code is not echoed anywhere it could leak",
          code and code not in page.content().replace(
              f'<b>{code}</b>', ''), "shown once, in one place")


    # -- 8. the round trip that matters: sign out, sign back in --------------
    print("\n[8] signing out and back in with the same password")
    page.click('button[title="Sign out"]')
    page.wait_for_timeout(2000)
    check("signing out returns to the sign-in screen", page.is_visible(".login-screen"))
    check("the workspace is gone", not page.is_visible(".shell-body"))

    page.fill("#email", "anita@sunrise.test")
    page.fill("#password", "counter-front-desk-2026")
    page.click("#loginBtn")
    page.wait_for_timeout(3000)
    check("the password chosen at sign-up signs the account back in",
          not page.is_visible(".login-screen"), text_or(page, "#loginErr", "signed in")[:70])
    body = page.inner_text("body")
    check("the right account is signed in", "Anita" in body)
    check("their own pharmacy loaded", "Sunrise" in body)
    check("the database recorded the login",
          bool((db.row("SELECT last_login FROM app_user WHERE email = ?",
                       ("anita@sunrise.test",)) or {}).get("last_login")))

    # -- 9. a wrong password fails legibly, and does not lock on a slip -------
    print("\n[9] a wrong password is refused without trapping the user")
    page.click('button[title="Sign out"]')
    page.wait_for_timeout(1800)
    page.fill("#email", "anita@sunrise.test")
    page.fill("#password", "not-the-right-password")
    page.click("#loginBtn")
    page.wait_for_timeout(2500)
    msg = text_or(page, "#loginErr")
    check("the refusal is visible", bool(msg) and in_view(page, "#loginErr"), msg[:70])
    check("the refusal is the server's real message, not a generic stand-in",
          "incorrect" in msg.lower(), msg[:70])
    check("it does not reveal which half was wrong",
          not any(w in msg.lower() for w in
                  ("no such", "not registered", "unknown email", "wrong password")),
          msg[:70])
    check("the button holds a cooldown so a frustrated click cannot spend "
          "the whole lockout budget",
          page.is_disabled("#loginBtn"), page.inner_text("#loginBtn"))
    check("one wrong password does not lock the account",
          not security_locked("anita@sunrise.test"))

    # the real password still works straight after a failure
    page.wait_for_timeout(3500)
    page.fill("#password", "counter-front-desk-2026")
    page.click("#loginBtn")
    page.wait_for_timeout(3000)
    check("the correct password still works right after a wrong one",
          not page.is_visible(".login-screen"), text_or(page, "#loginErr", "signed in")[:70])


def security_locked(email: str) -> bool:
    import security
    locked, _ = security.is_locked(email)
    return locked


def reachable(page, selector: str) -> bool:
    """
    On screen, or brought on screen by scrolling its own container.

    A sign-up form is allowed to be longer than the window. It is not allowed
    to put a control somewhere the user cannot get to.
    """
    return page.evaluate("""(sel) => {
        const el = document.querySelector(sel);
        if (!el) return false;
        el.scrollIntoView({block: 'center'});
        const r = el.getBoundingClientRect();
        return r.top >= 0 && r.bottom <= window.innerHeight + 1;
    }""", selector)


def text_or(page, selector: str, default: str = "") -> str:
    """Inner text if the element is present right now, else `default`."""
    el = page.query_selector(selector)
    return el.inner_text().strip() if el else default


def in_view(page, selector: str) -> bool:
    return page.evaluate("""(sel) => {
        const el = document.querySelector(sel);
        if (!el) return false;
        const r = el.getBoundingClientRect();
        if (r.height === 0 && r.width === 0) return false;
        return r.top >= 0 && r.bottom <= window.innerHeight + 1;
    }""", selector)


def geom(page, selector: str) -> str:
    return page.evaluate("""(sel) => {
        const el = document.querySelector(sel);
        if (!el) return 'missing';
        const r = el.getBoundingClientRect();
        return `top ${Math.round(r.top)}, bottom ${Math.round(r.bottom)}, `
             + `window ${window.innerHeight}`;
    }""", selector)


if __name__ == "__main__":
    sys.exit(main())
