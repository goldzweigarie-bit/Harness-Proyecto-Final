"""Generate the synthetic company database (a B2B IT distributor in Latin America).

Deterministic: the same seed always produces the same rows, so task answers can be
fixed in task.json. All names and numbers are invented.

    python3 -m harness.datagen            # writes data/company.db
"""
from __future__ import annotations

import random
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

SEED = 2026
DEFAULT_DB = Path(__file__).resolve().parents[1] / "data" / "company.db"

COUNTRIES = ["Mexico", "Colombia", "Chile", "Peru", "Argentina", "Costa Rica", "Panama"]
SEGMENTS = ["Enterprise", "Mid-market", "Government", "Education"]
PREFIX = ["Grupo", "Servicios", "Comercial", "Industrias", "Corporativo", "Red", "Sistemas"]
STEM = ["Andino", "Pacifico", "Aurora", "Sierra", "Delta", "Lumen", "Altiplano", "Boreal", "Cumbre", "Litoral",
        "Nexo", "Orion", "Quetzal", "Rivera", "Solaris", "Tierra", "Vertice", "Zenit"]
PRODUCTS = [  # (category, name, list price USD)
    ("Security", "Next-gen firewall, branch", 2400), ("Security", "Next-gen firewall, datacenter", 18500),
    ("Security", "Endpoint protection, 100 seats", 3900), ("Networking", "Wi-Fi 7 access point", 690),
    ("Networking", "48-port access switch", 3100), ("Networking", "Core switch", 21000),
    ("Compute", "Rack server, 2 sockets", 9800), ("Compute", "Business laptop", 1350),
    ("Compute", "Workstation", 3600), ("Data", "In-memory database, annual license", 12000),
    ("Data", "Managed cache service, annual", 7200), ("Services", "Installation, per day", 850),
    ("Services", "Support contract, annual", 4500),
]
DEPARTMENTS = {"Sales": (52_000, 140_000), "Engineering": (60_000, 165_000), "Support": (38_000, 85_000),
               "Finance": (55_000, 130_000), "Operations": (40_000, 95_000)}
TITLES = {"Sales": ["Account Executive", "Sales Manager", "Sales Engineer"],
          "Engineering": ["Network Engineer", "Security Engineer", "Solutions Architect"],
          "Support": ["Support Analyst", "Support Lead"], "Finance": ["Financial Analyst", "Controller"],
          "Operations": ["Logistics Coordinator", "Operations Manager"]}
FIRST = ["Ana", "Luis", "Maria", "Jorge", "Sofia", "Diego", "Valeria", "Carlos", "Lucia", "Andres", "Camila",
         "Mateo", "Paula", "Javier", "Daniela", "Ricardo", "Fernanda", "Tomas", "Elena", "Pablo"]
LAST = ["Ramirez", "Torres", "Vargas", "Castillo", "Mendoza", "Rojas", "Herrera", "Navarro", "Cruz", "Salinas",
        "Ortega", "Fuentes", "Ibarra", "Lozano", "Pineda", "Quiroga"]

SCHEMA = """
CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT NOT NULL, country TEXT NOT NULL, segment TEXT NOT NULL);
CREATE TABLE products (id INTEGER PRIMARY KEY, sku TEXT NOT NULL, name TEXT NOT NULL, category TEXT NOT NULL,
                       list_price REAL NOT NULL);
CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(id),
                     order_date TEXT NOT NULL, status TEXT NOT NULL);
CREATE TABLE order_items (order_id INTEGER NOT NULL REFERENCES orders(id),
                          product_id INTEGER NOT NULL REFERENCES products(id),
                          quantity INTEGER NOT NULL, unit_price REAL NOT NULL);
CREATE TABLE employees (id INTEGER PRIMARY KEY, name TEXT NOT NULL, department TEXT NOT NULL, title TEXT NOT NULL,
                        country TEXT NOT NULL, hire_date TEXT NOT NULL, salary INTEGER NOT NULL);
"""


def generate(path: Path = DEFAULT_DB, seed: int = SEED) -> Path:
    rnd = random.Random(seed)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)

    names = set()
    while len(names) < 60:
        names.add(f"{rnd.choice(PREFIX)} {rnd.choice(STEM)} {rnd.choice(['SA de CV', 'SAS', 'SpA', 'SAC', 'SA'])}")
    customers = [(i, n, rnd.choice(COUNTRIES), rnd.choice(SEGMENTS)) for i, n in enumerate(sorted(names), 1)]
    con.executemany("INSERT INTO customers VALUES (?,?,?,?)", customers)

    con.executemany("INSERT INTO products VALUES (?,?,?,?,?)",
                    [(i, f"{c[:3].upper()}-{i:03d}", n, c, p) for i, (c, n, p) in enumerate(PRODUCTS, 1)])

    start, oid = date(2025, 1, 1), 0
    for day in range(365 + 273):  # 2025-01-01 .. 2026-09-30
        for _ in range(rnd.choice([0, 1, 1, 2])):
            oid += 1
            d = start + timedelta(days=day)
            status = rnd.choices(["completed", "cancelled", "pending"], [88, 7, 5])[0]
            con.execute("INSERT INTO orders VALUES (?,?,?,?)", (oid, rnd.randint(1, len(customers)), d.isoformat(), status))
            for pid in rnd.sample(range(1, len(PRODUCTS) + 1), rnd.randint(1, 4)):
                price = PRODUCTS[pid - 1][2] * rnd.choice([1.0, 0.95, 0.9, 0.85])
                con.execute("INSERT INTO order_items VALUES (?,?,?,?)", (oid, pid, rnd.randint(1, 12), round(price, 2)))

    emp = []
    for i in range(1, 81):
        dept = rnd.choice(list(DEPARTMENTS))
        lo, hi = DEPARTMENTS[dept]
        hired = date(2015, 1, 1) + timedelta(days=rnd.randint(0, 4000))
        emp.append((i, f"{rnd.choice(FIRST)} {rnd.choice(LAST)}", dept, rnd.choice(TITLES[dept]),
                    rnd.choice(COUNTRIES), hired.isoformat(), rnd.randrange(lo, hi, 500)))
    con.executemany("INSERT INTO employees VALUES (?,?,?,?,?,?,?)", emp)
    con.commit()
    con.close()
    return path


def ensure(path: Path = DEFAULT_DB) -> Path:
    return path if Path(path).exists() else generate(path)


if __name__ == "__main__":
    out = generate(Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_DB)
    con = sqlite3.connect(out)
    for t in ["customers", "products", "orders", "order_items", "employees"]:
        print(f"{t:12} {con.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]:>6} rows")
    print(f"written to {out}")
