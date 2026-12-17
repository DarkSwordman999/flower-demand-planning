
"""Exercise six authenticated role scenarios on a seeded or empty staging instance."""
import argparse
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from getpass import getpass
from threading import Barrier
from time import perf_counter, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

SCENARIOS = {
    "director": ["/api/reports", "/api/purchasing/orders", "/api/admin/audit?limit=20"],
    "buyer": ["/api/nsi/suppliers", "/api/purchasing/orders", "/api/nsi/products"],
    "storekeeper": ["/api/receiving/orders", "/api/receiving/acts", "/api/nsi/locations"],
    "florist": ["/api/expiry/recommendations", "/api/expiry/expired", "/api/sales"],
    "shop": ["/api/online-orders", "/api/nsi/products", "/api/nsi/locations"],
    "analyst": ["/api/forecast/status", "/api/forecast/models", "/api/reports"],
}
ROLE_CODES = {"shop": "shop_manager"}
SEARCH = "QA Render O'Connor"


def run_role(base, prefix, alias, password, barrier, rounds):
    samples = []

    def request(method, path, *, token=None, data=None, expected=200):
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if data:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        start = perf_counter()
        status = None
        payload = None
        try:
            with urlopen(Request(base + path, data=data, headers=headers, method=method), timeout=25) as response:
                status = response.status
                payload = json.load(response)
        except HTTPError as exc:
            with exc:
                status = exc.code
        except (URLError, TimeoutError, ValueError):
            pass
        samples.append({"method": method, "path": path, "status": status, "expected": expected,
                        "ms": round((perf_counter() - start) * 1000, 1),
                        "ok": status == expected and (expected != 200 or payload is not None)})
        return payload

    login = f"{prefix}{alias}"
    barrier.wait()
    started = datetime.now(timezone.utc).isoformat()
    result = request("POST", "/api/auth/token", data=urlencode({"username": login, "password": password}).encode())
    if not result or not result.get("access_token"):
        return {"role": alias, "started": started, "finished": datetime.now(timezone.utc).isoformat(),
                "role_verified": False, "samples": samples}
    token = result["access_token"]
    identity = request("GET", "/api/auth/me", token=token)
    verified = bool(identity and identity.get("role") == ROLE_CODES.get(alias, alias))
    for cycle in range(rounds):
        for path in SCENARIOS[alias]:
            request("GET", path, token=token)
        if cycle + 1 < rounds:
            sleep(1)
    if alias == "buyer":
        request("GET", "/api/nsi/products?" + urlencode({"q": SEARCH}), token=token)
    if alias == "florist":
        request("GET", "/api/admin/users", token=token, expected=403)
    return {"role": alias, "started": started, "finished": datetime.now(timezone.utc).isoformat(),
            "role_verified": verified, "samples": samples}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--prefix", default="qa-render-")
    parser.add_argument("--rounds", type=int, choices=range(1, 4), default=3)
    parser.add_argument("--start-delay", type=int, choices=range(0, 16), default=0,
                        help="Seconds to synchronise an independent administrator session")
    args = parser.parse_args()
    base = args.url.rstrip("/")
    url = urlsplit(base)
    if url.scheme != "https" or not url.netloc or url.path or url.query or url.fragment or url.username:
        parser.error("Provide the HTTPS origin of the authorised test instance")
    passwords = {r: os.getenv(f"FLORA_QA_{r.upper()}_PASSWORD") or getpass(f"{args.prefix}{r} password: ")
                 for r in SCENARIOS}
    barrier = Barrier(len(SCENARIOS))
    sleep(args.start_delay)
    with ThreadPoolExecutor(max_workers=len(SCENARIOS)) as pool:
        futures = [pool.submit(run_role, base, args.prefix, alias, password, barrier, args.rounds)
                   for alias, password in passwords.items()]
        results = [f.result() for f in futures]
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return any(not row["role_verified"] or not all(sample["ok"] for sample in row["samples"]) for row in results)


if __name__ == "__main__":
    raise SystemExit(main())

