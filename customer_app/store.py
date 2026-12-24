"""The pretend store: which tunes fit, payment, and the download.

The real one will run on a server and answer the same four questions
(find, start_payment, payment_state, download). The payment page is a small
page this program shows in the browser from this PC; it asks for no card
details and takes no money.
"""

import http.server
import json
import secrets
import threading

from . import package
from .car import pretend_software


class StoreError(Exception):
    pass


# Sample tunes: names, words and prices are placeholders for Gordon's own.
TUNES = [
    dict(id="stage1", name="Stage 1", price=399, fits={"ecu": "DEMO-ENG-A"},
         text="More power and torque for a car with no other changes.",
         needs="Needs 91 octane fuel or better."),
    dict(id="stage1-tcu", name="Stage 1 + gearbox", price=549, fits={"ecu": "DEMO-ENG-A", "tcu": "DEMO-GBX-A"},
         text="Stage 1, plus quicker shifts set up to match it.",
         needs="Needs 91 octane fuel or better. Automatic gearbox only."),
    dict(id="economy", name="Smooth daily", price=299, fits={"ecu": "DEMO-ENG-A"},
         text="Gentler throttle and stronger pull at low engine speed.",
         needs="Runs on the fuel Volvo recommends."),
]

_PAGE = """<!doctype html><html><head><meta charset=utf-8><meta name=viewport content="width=device-width">
<title>Pretend payment</title><style>body{font:17px system-ui,sans-serif;background:#eef1f4;color:#1a1a1a;margin:0}
main{max-width:430px;margin:9vh auto;background:#fff;border-radius:14px;padding:30px;box-shadow:0 2px 14px #0002}
.demo{background:#fff3cd;color:#664d03;border-radius:8px;padding:10px 14px;font-size:15px}
h1{font-size:23px;margin:22px 0 4px}.price{font-size:32px;font-weight:700;margin:0 0 22px}
button{width:100%%;padding:14px;font:600 17px system-ui,sans-serif;border:0;border-radius:9px;margin-top:10px;cursor:pointer;
background:#1f6aa5;color:#fff}button.no{background:#dde2e7;color:#1a1a1a}</style></head><body><main>
<div class=demo>Pretend payment page. No money is taken. Stripe's real page would ask for the card here.</div>
%s</main></body></html>"""


def make_package(tune, part):
    """The made-up changes of a sample tune."""
    stock = pretend_software(tune["fits"][part], part)
    tuned = bytearray(stock)
    start = 0x1C4000 if part == "ecu" else 0x70000
    for n in range(24):
        at = start + n * 0x400
        for i in range(at, at + 64):
            tuned[i] ^= 0x10 + len(tune["id"])
    return package.make(part, stock, bytes(tuned))


class PretendStore:
    def __init__(self, folder):
        self._file = folder / "pretend-store.json"
        self.online = True
        self._orders = {}
        self._server = None
        self._stock = {}
        self._packages = {}
        for tune in TUNES:
            for part, name in tune["fits"].items():
                pkg = self._packages[(tune["id"], part)] = make_package(tune, part)
                self._stock[(part, pkg["before"])] = name
        try:
            self._sold = [tuple(s) for s in json.loads(self._file.read_text())]
        except (OSError, ValueError, TypeError):
            self._sold = []

    def _check(self):
        if not self.online:
            raise StoreError("The app can't reach the store. Check the internet connection and try again.")

    # -- which tunes fit --
    def find(self, vin, serial, prints):
        """prints: {part: fingerprint}. Says what each part's software is, and
        lists the tunes made for exactly that."""
        self._check()
        parts = {}
        for part, mark in prints.items():
            info = {"software": self._stock.get((part, mark)), "tune": None}
            for (tune_id, p), pkg in self._packages.items():
                if p == part and pkg["after"] == mark:
                    info = {"software": self._stock[(part, pkg["before"])], "tune": tune_id}
            parts[part] = info
        tunes = []
        for tune in TUNES:
            if all(parts.get(p, {}).get("software") == name for p, name in tune["fits"].items()):
                installed = all(prints[p] == self._packages[(tune["id"], p)]["after"] for p in tune["fits"])
                others = [p for p in prints if p not in tune["fits"] and parts[p]["tune"]]
                tunes.append(dict(tune, owned=self.owns(vin, serial, tune["id"]), installed=installed and not others))
        return {"parts": parts, "tunes": tunes}

    def owns(self, vin, serial, tune_id):
        return (vin, serial, tune_id) in self._sold

    # -- payment --
    def start_payment(self, vin, serial, tune_id):
        """Returns (order, web address of the payment page)."""
        self._check()
        tune = next(t for t in TUNES if t["id"] == tune_id)
        if self._server is None:
            self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
            self._server.daemon_threads = True
            threading.Thread(target=self._server.serve_forever, daemon=True).start()
        order = secrets.token_urlsafe(12)
        self._orders[order] = {"state": "waiting", "tune": tune, "vin": vin, "serial": serial}
        return order, f"http://127.0.0.1:{self._server.server_address[1]}/{order}"

    def payment_state(self, order):
        """'waiting', 'paid', 'declined' or 'cancelled'."""
        return self._orders[order]["state"]

    def cancel(self, order):
        self._answer(order, "cancelled")

    def _answer(self, order, state):
        o = self._orders[order]
        if o["state"] != "waiting":
            return
        if state == "paid" and not self.owns(o["vin"], o["serial"], o["tune"]["id"]):
            self._sold.append((o["vin"], o["serial"], o["tune"]["id"]))
            self._file.write_text(json.dumps(self._sold))
        o["state"] = state

    def _handler(store):  # noqa: N805 - `self` is the web request below
        class Page(http.server.BaseHTTPRequestHandler):
            def _order(self):
                return store._orders.get(self.path.strip("/"))

            def _send(self, inner, code=200):
                body = (_PAGE % inner).encode()
                self.send_response(code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _show(self, o):
                if o["state"] == "waiting":
                    self._send(f"<h1>{o['tune']['name']}</h1><p class=price>${o['tune']['price']}</p>"
                               "<form method=post><button name=do value=paid>Pay (pretend)</button>"
                               "<button class=no name=do value=declined>Pretend the card is declined</button></form>")
                else:
                    self._send({"paid": "<h1>Paid</h1><p>You can close this page and go back to the app.</p>",
                                "declined": "<h1>Card declined</h1><p>Nothing was charged. Go back to the app to try "
                                            "again.</p>"}.get(o["state"], "<h1>This order was cancelled</h1>"))

            def do_GET(self):
                o = self._order()
                self._show(o) if o else self._send("<h1>Nothing here</h1>", 404)

            def do_POST(self):
                o = self._order()
                if not o:
                    return self._send("<h1>Nothing here</h1>", 404)
                size = min(int(self.headers.get("Content-Length") or 0), 200)
                answer = self.rfile.read(size).decode("ascii", "replace")
                store._answer(self.path.strip("/"), "paid" if answer == "do=paid" else "declined")
                self._show(o)

            def log_message(self, *args):
                pass
        return Page

    # -- download --
    def download(self, vin, serial, tune_id):
        self._check()
        if not self.owns(vin, serial, tune_id):
            raise StoreError("This tune hasn't been bought for this car.")
        return package.dumps([pkg for (t, _p), pkg in self._packages.items() if t == tune_id])

    def forget(self):
        self._sold, self._orders = [], {}
        self._file.unlink(missing_ok=True)
