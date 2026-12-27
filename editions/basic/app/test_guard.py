"""Функциональный тест конкурентной продажи; не обучающие данные."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Barrier

import db
import logic


def test_two_shoppers_one_batch(tmp_path):
    file = tmp_path / "basic.db"
    today = date.today()
    db.create_tables(file)
    with db.connect(file) as s:
        s.execute("INSERT INTO products(name,price,purchase_price,shelf_life_days) VALUES ('Роза',150,50,5)")
        s.execute("INSERT INTO batches(product_id,received_date,expiry_date,quantity,remaining) VALUES (1,?,?,5,5)",
                  (today.isoformat(), (today + timedelta(days=4)).isoformat()))
        s.execute("INSERT INTO batches(product_id,received_date,expiry_date,quantity,remaining) VALUES (1,?,?,8,8)",
                  ((today - timedelta(days=5)).isoformat(), (today - timedelta(days=1)).isoformat()))
    gate = Barrier(2)
    def buy(_):
        with db.connect(file) as s:
            gate.wait(timeout=10)
            try:
                logic.sell(s, 1, 5, today)
                return "sold"
            except ValueError:
                return "unavailable"
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(buy, range(2))) == ["sold", "unavailable"]
    with db.connect(file) as s:
        assert s.execute("SELECT SUM(quantity) FROM sales").fetchone()[0] == 5
        assert list(x[0] for x in s.execute("SELECT remaining FROM batches ORDER BY id")) == [0, 8]
