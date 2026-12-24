"""The customer app demo: rules without a window, then the window itself."""

import csv
import gc
import time
import urllib.request

import pytest

from customer_app import package
from customer_app.car import CarError, PretendCar, pretend_software
from customer_app.session import Recording, Session
from customer_app.store import PretendStore, StoreError


@pytest.fixture
def shop(tmp_path):
    car, store = PretendCar(tmp_path, pace=0), PretendStore(tmp_path)
    return Session(tmp_path, car, store)


def buy(s, tune_id, answer="paid"):
    order, page = s.store.start_payment(s.info["vin"], s.info["serial"], tune_id)
    assert "Pay (pretend)" in urllib.request.urlopen(page, timeout=5).read().decode()
    urllib.request.urlopen(page, data=f"do={answer}".encode(), timeout=5).read()
    return s.store.payment_state(order)


def tune(s, tune_id):
    return next(t for t in s.found["tunes"] if t["id"] == tune_id)


def flash(s, tune_id):
    s.flash(s.prepare_tune(tune(s, tune_id)))
    s.check()


def test_buy_flash_and_go_back_to_original(shop):
    shop.check()
    before = {p: shop.car.read(p) for p in ("ecu", "tcu")}
    assert {t["id"] for t in shop.found["tunes"]} == {"stage1", "stage1-tcu", "economy"}
    with pytest.raises(StoreError):
        shop.prepare_tune(tune(shop, "stage1-tcu"))          # not paid for
    assert buy(shop, "stage1-tcu") == "paid"
    flash(shop, "stage1-tcu")
    assert shop.installed()["id"] == "stage1-tcu"
    assert all(shop.car.read(p) != before[p] for p in before)
    shop.flash(shop.prepare_original())
    assert {p: shop.car.read(p) for p in before} == before
    shop.check()
    assert shop.installed() is None and tune(shop, "stage1-tcu")["owned"]


def test_changing_tune_puts_the_other_part_back(shop):
    shop.check()
    gearbox = shop.car.read("tcu")
    buy(shop, "stage1-tcu"), buy(shop, "economy")
    flash(shop, "stage1-tcu")
    flash(shop, "economy")
    assert shop.installed()["id"] == "economy" and shop.car.read("tcu") == gearbox


def test_original_can_be_worked_out_without_the_saved_copy(shop):
    shop.check()
    before = shop.car.read("ecu")
    buy(shop, "stage1")
    flash(shop, "stage1")
    shop._original("ecu").unlink()
    shop.flash(shop.prepare_original())
    assert shop.car.read("ecu") == before


def test_declined_card_sells_nothing(shop):
    shop.check()
    assert buy(shop, "stage1", "declined") == "declined"
    assert not shop.store.owns(shop.info["vin"], shop.info["serial"], "stage1")


def test_a_purchase_is_for_one_car(shop):
    shop.check()
    buy(shop, "stage1")
    shop.car.set_situation("manual")
    shop.check()
    assert {t["id"] for t in shop.found["tunes"]} == {"stage1", "economy"}      # no gearbox tune
    assert not tune(shop, "stage1")["owned"]


@pytest.mark.parametrize("situation", ["other_tune", "unknown"])
def test_unknown_software_gets_no_tunes_and_no_saved_original(shop, situation):
    shop.car.set_situation(situation)
    shop.check()
    assert shop.found["tunes"] == [] and shop.original("ecu") is None


@pytest.mark.parametrize("situation, kind", [("no_adapter", "adapter"), ("low_battery", "battery")])
def test_the_car_must_be_ready(shop, situation, kind):
    shop.check()
    buy(shop, "stage1")
    plan, before = shop.prepare_tune(tune(shop, "stage1")), shop.car.read("ecu")
    shop.car.set_situation(situation)
    with pytest.raises(CarError) as err:
        shop.flash(plan)
    assert err.value.kind == kind and shop.car.read("ecu") == before and shop.unfinished() is None


def test_loose_cable_is_finished_after_a_restart_without_internet(shop, tmp_path):
    shop.check()
    buy(shop, "stage1-tcu")
    shop.car.set_situation("cable")
    with pytest.raises(CarError):
        shop.flash(shop.prepare_tune(tune(shop, "stage1-tcu")))
    again = Session(tmp_path, PretendCar(tmp_path, pace=0), PretendStore(tmp_path))
    again.store.online = False
    again.check()                                 # must not take the half-written software for the original
    job = again.unfinished()
    assert job["name"] == "Stage 1 + gearbox"
    again.flash(job)
    again.store.online = True
    again.check()
    assert again.unfinished() is None and again.installed()["id"] == "stage1-tcu"


def test_package_refuses_other_software_and_damage():
    stock = pretend_software("DEMO-ENG-A", "ecu")
    tuned = bytearray(stock)
    tuned[0x1C4000] ^= 1
    pkg = package.make("ecu", stock, bytes(tuned))
    assert package.apply(pkg, stock) == bytes(tuned) and package.undo(pkg, bytes(tuned)) == stock
    with pytest.raises(package.PackageError):
        package.apply(pkg, pretend_software("DEMO-ENG-Z", "ecu"))
    text = package.dumps([pkg])
    assert package.loads(text) == [pkg]
    for bad in (text[:-5], text.replace(pkg["after"][:8], "00000000"), "[]", "null"):
        with pytest.raises(package.PackageError):
            package.loads(bad)
    pkg["changes"][0][0] = 0x90000                # outside what may be flashed
    with pytest.raises(package.PackageError):
        package.apply(pkg, stock)


def test_serial_number_does_not_change_the_fingerprint():
    a = bytearray(pretend_software("DEMO-ENG-A", "ecu"))
    mark = package.fingerprint("ecu", bytes(a))
    a[0x6000:0x6004] = b"1234"
    assert package.fingerprint("ecu", bytes(a)) == mark


def test_recording_uses_nodice_datalog_layout(tmp_path):
    r = Recording()
    r.add(5.0, [900.0] * 8), r.add(5.1, [8044.99] * 8)
    r.save(tmp_path / "log.csv")
    rows = list(csv.reader(open(tmp_path / "log.csv", encoding="utf-8")))
    assert rows[0][:2] == ["Time (s)", "Engine speed (rpm)"]
    assert rows[1][:2] == ["0.0000", "900"] and rows[2][:2] == ["0.1000", "8044.99"]


# -- the window ------------------------------------------------------------------------
@pytest.fixture
def app(tmp_path):
    tk = pytest.importorskip("tkinter")
    pytest.importorskip("customtkinter")
    from customer_app.app import App
    pages = []
    try:
        a = App(tmp_path, pace=0, open_page=pages.append)
    except tk.TclError as exc:
        pytest.skip(f"no screen: {exc}")
    a.opened = pages
    a.report_callback_exception = lambda *e: a.errors.append(e)
    a.errors = []
    yield a
    errors = a.errors
    if a.winfo_exists():
        a.unsaved = a.recording = None
        a.on_close()
    assert not errors


def words(widget):
    out = []
    for w in widget.winfo_children():
        if w.winfo_class() == "Label" and w.winfo_manager():
            out.append(str(w.cget("text")))
        out += words(w)
    return out


def until(app, text, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.update()
        if any(text in w for w in words(app.pages[app.tab])):
            return
        time.sleep(0.01)
    raise AssertionError(f"never saw {text!r}, but {words(app.pages[app.tab])}")


def situation(app, key):
    from customer_app.car import SITUATIONS
    label = dict(SITUATIONS)[key]
    app.situation.set(label)
    app.pick_situation(label)


def buy_in_window(app, tune_id):
    app.tune_buttons[tune_id].invoke()
    until(app, "terms of sale")
    assert app.pay_btn.cget("state") == "disabled"
    app.agree.toggle()
    app.pay_btn.invoke()
    until(app, "Waiting for your payment")
    gc.collect()        # else the page's thread may collect old windows' parts and wait for this one
    urllib.request.urlopen(app.opened[-1], data=b"do=paid", timeout=5).read()
    until(app, "Paid. The tune is yours.")


def start_flash(app):
    assert app.flash_btn.cget("state") == "disabled"
    for c in app.ready_checks:
        c.toggle()
    app.flash_btn.invoke()


def test_window_whole_way_through(app):
    app.check_car()
    until(app, "Stage 1 + gearbox")
    buy_in_window(app, "stage1")
    start_flash(app)
    until(app, "is in your car")
    app.check_car()
    until(app, "In your car now")
    app.show_tab("My car")
    until(app, "Stage 1")
    app.restore_btn.invoke()
    until(app, "Go back to the original software")
    start_flash(app)
    until(app, "Original software is in your car")


def test_window_loose_cable(app):
    situation(app, "cable")
    app.check_car()
    until(app, "Smooth daily")
    buy_in_window(app, "economy")
    start_flash(app)
    until(app, "The connection was lost")
    app.show_tab("My car")
    until(app, "Finish flashing")
    app.show_tab("Tunes")
    app.show_unfinished(app.session.unfinished())
    app.finish(app.session.unfinished())
    until(app, "is in your car")


def test_window_leaving_the_payment_ends_it(app):
    app.check_car()
    until(app, "Smooth daily")
    app.tune_buttons["economy"].invoke()
    app.agree.toggle()
    app.pay_btn.invoke()
    order = app.order
    app.show_choose()
    assert app.store.payment_state(order) == "cancelled" and app.order is None


def test_window_cant_close_while_writing(app):
    app.check_car()
    until(app, "Smooth daily")
    app.writing = True
    app._show_writing()
    app.on_close()
    assert app.winfo_exists()
    app.writing = False


@pytest.mark.parametrize("key, text", [("no_adapter", "Adapter not found"), ("low_battery", "battery is too low"),
                                       ("other_tune", "No tunes for this car yet"),
                                       ("no_internet", "Can't reach the store")])
def test_window_problems(app, key, text):
    situation(app, key)
    app.check_car()
    until(app, text)


def test_window_gauges_and_recording(app, tmp_path, monkeypatch):
    app.show_tab("Gauges")
    app.live_btn.invoke()
    app.rec_btn.invoke()
    end = time.monotonic() + 0.6
    while time.monotonic() < end:
        app.update()
    app.rec_btn.invoke()
    monkeypatch.setattr("customer_app.app.filedialog.asksaveasfilename", lambda **k: str(tmp_path / "x.csv"))
    app.save_btn.invoke()
    assert len((tmp_path / "x.csv").read_text(encoding="utf-8").splitlines()) >= 4
    app.live_btn.invoke()
    assert not app._live


def test_start_over_forgets_everything(app):
    app.check_car()
    until(app, "Stage 1")
    buy_in_window(app, "stage1")
    app.start_over()
    app.check_car()
    until(app, "$399")
