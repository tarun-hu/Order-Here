import sqlite3
import json
import os
from datetime import datetime

DB_PATH = "restaurant.db"

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS menu (
        item_id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL,
        price REAL NOT NULL,
        available_qty INTEGER NOT NULL,
        is_active BOOLEAN NOT NULL DEFAULT 1
    )
    """)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS orders (
        order_id TEXT PRIMARY KEY,
        customer_thread_id TEXT NOT NULL,
        items TEXT NOT NULL,
        status TEXT NOT NULL,
        manager_note TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        backup_items TEXT
    )
    """)
    try:
        cursor.execute("ALTER TABLE orders ADD COLUMN backup_items TEXT")
    except sqlite3.OperationalError:
        pass
    
    cursor.execute("SELECT COUNT(*) FROM menu")
    if cursor.fetchone()[0] == 0:
        menu_items = [
            ("Burger", 199.00, 10),
            ("Pizza", 399.00, 5),
            ("Fries", 99.00, 15),
            ("Coke", 39.00, 20),
            ("Salad", 149.00, 8)
        ]
        cursor.executemany(
            "INSERT INTO menu (name, price, available_qty) VALUES (?, ?, ?)",
            menu_items
        )
    conn.commit()
    conn.close()

def get_menu():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM menu WHERE is_active = 1")
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]

def get_menu_item_by_name(name):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM menu WHERE LOWER(name) = LOWER(?) AND is_active = 1", (name,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None

def get_menu_item_by_id(item_id):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM menu WHERE item_id = ? AND is_active = 1", (item_id,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None

def update_item_stock(item_id, delta):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("UPDATE menu SET available_qty = available_qty + ? WHERE item_id = ?", (delta, item_id))
    conn.commit()
    conn.close()

def get_order(order_id):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,))
    row = cursor.fetchone()
    conn.close()
    if row:
        d = dict(row)
        d["items"] = json.loads(d["items"])
        d["backup_items"] = json.loads(d["backup_items"]) if d.get("backup_items") else None
        return d
    return None

def get_latest_order_by_thread(thread_id):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM orders WHERE customer_thread_id = ? ORDER BY created_at DESC LIMIT 1", (thread_id,))
    row = cursor.fetchone()
    conn.close()
    if row:
        d = dict(row)
        d["items"] = json.loads(d["items"])
        d["backup_items"] = json.loads(d["backup_items"]) if d.get("backup_items") else None
        return d
    return None

def create_order_record(order_id, customer_thread_id, items, status):
    conn = get_db()
    cursor = conn.cursor()
    now = datetime.utcnow().isoformat() + "Z"
    cursor.execute(
        "INSERT INTO orders (order_id, customer_thread_id, items, status, created_at, updated_at, backup_items) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (order_id, customer_thread_id, json.dumps(items), status, now, now, None)
    )
    conn.commit()
    conn.close()

def update_order_record_status(order_id, status, manager_note=None):
    conn = get_db()
    cursor = conn.cursor()
    now = datetime.utcnow().isoformat() + "Z"
    if manager_note is not None:
        cursor.execute(
            "UPDATE orders SET status = ?, manager_note = ?, updated_at = ? WHERE order_id = ?",
            (status, manager_note, now, order_id)
        )
    else:
        cursor.execute(
            "UPDATE orders SET status = ?, updated_at = ? WHERE order_id = ?",
            (status, now, order_id)
        )
    conn.commit()
    conn.close()

def update_order_record_items(order_id, items):
    conn = get_db()
    cursor = conn.cursor()
    now = datetime.utcnow().isoformat() + "Z"
    cursor.execute(
        "UPDATE orders SET items = ?, updated_at = ? WHERE order_id = ?",
        (json.dumps(items), now, order_id)
    )
    conn.commit()
    conn.close()

def get_pending_orders():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM orders WHERE status = 'PENDING_APPROVAL' ORDER BY created_at ASC")
    rows = cursor.fetchall()
    conn.close()
    results = []
    for row in rows:
        d = dict(row)
        d["items"] = json.loads(d["items"])
        return_items = []
        for item in d["items"]:
            m_item = get_menu_item_by_id(item["item_id"])
            item_name = m_item["name"] if m_item else f"Unknown ({item['item_id']})"
            return_items.append({"item_id": item["item_id"], "name": item_name, "qty": item["qty"]})
        d["items"] = return_items
        results.append(d)
    return results

def backup_order_items(order_id, backup_items):
    conn = get_db()
    cursor = conn.cursor()
    now = datetime.utcnow().isoformat() + "Z"
    cursor.execute(
        "UPDATE orders SET backup_items = ?, updated_at = ? WHERE order_id = ?",
        (json.dumps(backup_items), now, order_id)
    )
    conn.commit()
    conn.close()

def clear_order_backup(order_id):
    conn = get_db()
    cursor = conn.cursor()
    now = datetime.utcnow().isoformat() + "Z"
    cursor.execute(
        "UPDATE orders SET backup_items = NULL, updated_at = ? WHERE order_id = ?",
        (now, order_id)
    )
    conn.commit()
    conn.close()

def get_completed_orders():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM orders WHERE status NOT IN ('PENDING_APPROVAL', 'COOKING', 'APPROVED') ORDER BY updated_at DESC")
    rows = cursor.fetchall()
    conn.close()
    results = []
    for row in rows:
        d = dict(row)
        d["items"] = json.loads(d["items"])
        return_items = []
        for item in d["items"]:
            m_item = get_menu_item_by_id(item["item_id"])
            item_name = m_item["name"] if m_item else f"Unknown ({item['item_id']})"
            return_items.append({"item_id": item["item_id"], "name": item_name, "qty": item["qty"]})
        d["items"] = return_items
        results.append(d)
    return results

def get_active_cooking_orders():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM orders WHERE status IN ('COOKING', 'APPROVED') ORDER BY created_at ASC")
    rows = cursor.fetchall()
    conn.close()
    results = []
    for row in rows:
        d = dict(row)
        d["items"] = json.loads(d["items"])
        return_items = []
        for item in d["items"]:
            m_item = get_menu_item_by_id(item["item_id"])
            item_name = m_item["name"] if m_item else f"Unknown ({item['item_id']})"
            return_items.append({"item_id": item["item_id"], "name": item_name, "qty": item["qty"]})
        d["items"] = return_items
        results.append(d)
    return results

def add_menu_item(name, price, available_qty):
    conn = get_db()
    cursor = conn.cursor()
    # Check if item already exists (could be soft deleted)
    cursor.execute("SELECT item_id, is_active FROM menu WHERE LOWER(name) = LOWER(?)", (name,))
    row = cursor.fetchone()
    if row:
        item_id = row[0]
        # Reactivate item and update details
        cursor.execute(
            "UPDATE menu SET name = ?, price = ?, available_qty = ?, is_active = 1 WHERE item_id = ?",
            (name, price, available_qty, item_id)
        )
        conn.commit()
        conn.close()
        return item_id
    else:
        cursor.execute(
            "INSERT INTO menu (name, price, available_qty, is_active) VALUES (?, ?, ?, 1)",
            (name, price, available_qty)
        )
        item_id = cursor.lastrowid
        conn.commit()
        conn.close()
        return item_id

def update_menu_item(item_id, name, price, available_qty):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE menu SET name = ?, price = ?, available_qty = ? WHERE item_id = ?",
        (name, price, available_qty, item_id)
    )
    conn.commit()
    conn.close()

def delete_menu_item(item_id):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("UPDATE menu SET is_active = 0 WHERE item_id = ?", (item_id,))
    conn.commit()
    conn.close()
