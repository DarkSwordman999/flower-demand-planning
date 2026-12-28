"""Capture a real local demo UI. Never opens a production database or sends external requests."""
from __future__ import annotations

import argparse
import io
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "floraplan"
PREFIX = PACKAGE.upper() + "_"


def login(page, base, user):
    page.goto(base + "/")
    page.evaluate("localStorage.clear()")
    page.goto(base + "/")
    page.fill("#login", user)
    page.fill("#password", "demo")
    page.click("button[type=submit]")
    page.wait_for_selector(".ant-layout-sider", timeout=20000)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", default=os.environ.get("E2E_BROWSER_PATH"))
    parser.add_argument("--output", type=Path, default=ROOT / "docs" / "screenshots")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    static = ROOT / "backend" / PACKAGE / "static" / "index.html"
    if not static.is_file():
        raise SystemExit("Build frontend first: npm ci && npm run build")
    with tempfile.TemporaryDirectory(prefix=PACKAGE+"-capture-") as directory:
        # Force isolated SQLite, disable external integrations and background jobs.
        data = Path(directory)
        env = {k:v for k,v in os.environ.items() if not k.startswith(PREFIX)}
        env.update({PREFIX+"DATA_DIR":str(data), PREFIX+"DATABASE_URL":"sqlite:///"+(data/"demo.sqlite").as_posix(),
                    PREFIX+"ENVIRONMENT":"development", PREFIX+"SCHEDULER_ENABLED":"false",
                    PREFIX+"RATE_LIMIT_ENABLED":"false", PREFIX+"RATE_LIMIT_REDIS_URL":"",
                    PREFIX+"SECRET_KEY":"", PREFIX+"SCORING_URL":"", PREFIX+"LDAP_URL":"",
                    PREFIX+"SMTP_HOST":"", PREFIX+"SHOP_WEBHOOK_URL":"", PREFIX+"WEATHER_ENABLED":"false",
                    PREFIX+"FORECAST_WORKERS":"1"})
        prep = 'from floraplan import db,migrate\nfrom floraplan.demo import generate\nfrom floraplan.services import forecasting\nmigrate.upgrade()\nwith db.session() as s:\n generate(s,history_days=200,sim_days=21,log=lambda m:None)\n forecasting.run(s)\n'
        subprocess.run([sys.executable,"-c",prep],cwd=ROOT/"backend",env=env,check=True,timeout=600)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port=sock.getsockname()[1]
        base=f"http://127.0.0.1:{port}"
        with (data/"server.log").open("w") as log:
            proc=subprocess.Popen([sys.executable,"-m","uvicorn",PACKAGE+".main:app",
                                   "--host","127.0.0.1","--port",str(port),"--no-access-log"],
                                   cwd=ROOT/"backend",env=env,stdout=log,stderr=log)
            try:
                for _ in range(120):
                    try:
                        if httpx.get(base+"/api/health",trust_env=False,timeout=2).status_code==200:
                            break
                    except httpx.HTTPError:
                        time.sleep(.2)
                else:
                    raise RuntimeError("local demo API did not become ready")
                with sync_playwright() as pw:
                    browser=pw.chromium.launch(executable_path=args.browser,headless=True)
                    context=browser.new_context(viewport={"width":1440,"height":900},locale="ru-RU")
                    page=context.new_page()
                    # Block any network destinations outside the isolated demo service.
                    page.route("**/*",lambda route: route.continue_() if route.request.url.startswith(base+"/") else route.abort())
                    errors=[]
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    frames=[]; durations=[]
                    def capture(name, duration=2400):
                        page.wait_for_timeout(500)
                        raw=page.screenshot(animations="disabled")
                        (args.output/(name+".png")).write_bytes(raw)
                        frames.append(Image.open(io.BytesIO(raw)).convert("RGB"))
                        durations.append(duration)
                    login(page,base,"buyer")
                    page.wait_for_selector(".ant-layout-content")
                    capture("latest-dashboard",2500)
                    page.goto(base+"/forecast")
                    page.wait_for_selector(".ant-layout-content")
                    page.wait_for_timeout(1000)
                    capture("latest-forecast",2600)
                    page.goto(base+"/purchasing")
                    page.click(".ant-tabs-tab:has-text('Расчёт заказа')")
                    create=page.locator("button:has-text('Создать черновик заказа')")
                    for i in range(6):
                        page.locator(".ant-tabs-tabpane-active .ant-select").first.click()
                        page.locator(".ant-select-dropdown:visible .ant-select-item-option").nth(i).click()
                        page.click("button:has-text('Рассчитать')")
                        page.wait_for_selector("text=Сумма заказа")
                        if create.is_enabled():
                            break
                    assert create.is_enabled()
                    capture("latest-order-calculation",3000)
                    create.click()
                    page.wait_for_url("**/purchasing/orders/*")
                    page.wait_for_selector(".ant-tag:has-text('Черновик')")
                    capture("latest-order-draft",2600)
                    login(page,base,"florist")
                    page.goto(base+"/expiry")
                    page.wait_for_selector("tr.ant-table-row")
                    capture("latest-expiry",2400)
                    if errors:
                        raise AssertionError(errors)
                    frames[0].save(args.output/'floraplan-demo.gif',save_all=True,append_images=frames[1:],
                                   duration=durations,loop=0,optimize=True,disposal=2)
                    browser.close()
            finally:
                proc.terminate()
                proc.wait(timeout=15)


if __name__=="__main__":
    main()
