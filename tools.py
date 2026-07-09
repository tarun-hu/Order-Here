import uuid
from typing import Literal
from langchain_core.tools import tool
from langchain_core.runnables import RunnableConfig
import db

def resolve_items(items: list[dict]) -> tuple[list[dict], str | None]:
    resolved = []
    for item in items:
        name = item.get("name")
        qty = item.get("qty", 1)
        if not name:
            return [], "Missing item name"
        db_item = db.get_menu_item_by_name(name)
        if not db_item:
            return [], f"Item '{name}' is not on the menu"
        resolved.append({
            "item_id": db_item["item_id"],
            "name": db_item["name"],
            "qty": qty,
            "price": db_item["price"]
        })
    return resolved, None

@tool
def check_item_availability(item_name: str, qty: int) -> dict:
    """Checks if a menu item is available in the requested quantity."""
    db_item = db.get_menu_item_by_name(item_name)
    if not db_item:
        return {"available": False, "reason": f"Item '{item_name}' not found."}
    if db_item["available_qty"] >= qty:
        return {"available": True, "reason": "In stock."}
    return {"available": False, "reason": f"Only {db_item['available_qty']} left in stock."}

@tool
def check_order_feasibility(items: list[dict]) -> dict:
    """Checks if a list of items can be fulfilled based on current stock."""
    resolved, err = resolve_items(items)
    if err:
        return {"feasible": False, "reason": err}
    for item in resolved:
        db_item = db.get_menu_item_by_id(item["item_id"])
        if not db_item or db_item["available_qty"] < item["qty"]:
            name = item["name"]
            avail = db_item["available_qty"] if db_item else 0
            return {"feasible": False, "reason": f"Insufficient stock for '{name}'. Requested: {item['qty']}, Available: {avail}"}
    return {"feasible": True, "reason": "All items are in stock."}

@tool
def create_order(items: list[dict], config: RunnableConfig) -> dict:
    """Creates a new restaurant order and submits it for manager approval."""
    thread_id = config.get("configurable", {}).get("thread_id", "default_thread")
    resolved, err = resolve_items(items)
    if err:
        return {"order_id": None, "status": "ERROR", "reason": err}
    
    feasibility = check_order_feasibility.func(items)
    order_id = uuid.uuid4().hex[:8]
    
    db_items = [{"item_id": x["item_id"], "qty": x["qty"]} for x in resolved]
    
    if feasibility["feasible"]:
        status = "PENDING_APPROVAL"
        db.create_order_record(order_id, thread_id, db_items, status)
        return {"order_id": order_id, "status": status, "reason": "Order submitted. Waiting for manager approval."}
    else:
        status = "REJECTED_INFEASIBLE"
        db.create_order_record(order_id, thread_id, db_items, status)
        return {"order_id": order_id, "status": status, "reason": feasibility["reason"]}

@tool
def modify_order(order_id: str, new_items: list[dict]) -> dict:
    """Modifies an existing order's items, restoring stock and rechecking feasibility if already approved."""
    order = db.get_order(order_id)
    if not order:
        return {"success": False, "reason": f"Order {order_id} not found."}
    
    resolved, err = resolve_items(new_items)
    if err:
        return {"success": False, "reason": err}
    
    old_status = order["status"]
    db_new_items = [{"item_id": x["item_id"], "qty": x["qty"]} for x in resolved]
    
    if old_status in ["APPROVED", "COOKING"]:
        for item in order["items"]:
            db.update_item_stock(item["item_id"], item["qty"])
        
        feasibility = check_order_feasibility.func(new_items)
        if feasibility["feasible"]:
            db.backup_order_items(order_id, order["items"])
            db.update_order_record_items(order_id, db_new_items)
            db.update_order_record_status(order_id, "PENDING_APPROVAL")
            return {"success": True, "status": "PENDING_APPROVAL", "order_id": order_id, "reason": "Stock restored, new items feasible. Submitted for re-approval."}
        else:
            for item in order["items"]:
                db.update_item_stock(item["item_id"], -item["qty"])
            return {"success": False, "reason": f"Modification rejected: {feasibility['reason']}. Original order remains active."}
            
    else:
        feasibility = check_order_feasibility.func(new_items)
        if feasibility["feasible"]:
            db.update_order_record_items(order_id, db_new_items)
            db.update_order_record_status(order_id, "PENDING_APPROVAL")
            return {"success": True, "status": "PENDING_APPROVAL", "order_id": order_id, "reason": "Order items updated. Waiting for manager approval."}
        else:
            return {"success": False, "reason": f"Modification rejected: {feasibility['reason']}."}

@tool
def get_order_status(order_id: str) -> dict:
    """Gets details and current status of an order."""
    order = db.get_order(order_id)
    if not order:
        return {"error": "Order not found."}
    
    items_detail = []
    for item in order["items"]:
        m_item = db.get_menu_item_by_id(item["item_id"])
        items_detail.append({
            "name": m_item["name"] if m_item else "Unknown",
            "qty": item["qty"],
            "price": m_item["price"] if m_item else 0.0
        })
    
    return {
        "order_id": order["order_id"],
        "status": order["status"],
        "items": items_detail,
        "manager_note": order["manager_note"],
        "created_at": order["created_at"]
    }

@tool
def update_order_status(order_id: str, decision: Literal["approve", "reject"], note: str = "") -> dict:
    """Updates order status based on manager decision. Deducts stock on approval."""
    order = db.get_order(order_id)
    if not order:
        return {"success": False, "reason": f"Order {order_id} not found."}
        
    if decision == "approve":
        if order["status"] in ["APPROVED", "COOKING"]:
            return {"success": True, "status": order["status"], "reason": "Order already approved."}
            
        for item in order["items"]:
            m_item = db.get_menu_item_by_id(item["item_id"])
            if not m_item or m_item["available_qty"] < item["qty"]:
                name = m_item["name"] if m_item else f"ID {item['item_id']}"
                avail = m_item["available_qty"] if m_item else 0
                db.update_order_record_status(order_id, "REJECTED_INFEASIBLE", f"Auto-rejected during approval: Insufficient stock for '{name}'.")
                return {"success": False, "reason": f"Insufficient stock for '{name}' during approval. Requested: {item['qty']}, Available: {avail}."}
                
        for item in order["items"]:
            db.update_item_stock(item["item_id"], -item["qty"])
            
        db.clear_order_backup(order_id)
        db.update_order_record_status(order_id, "COOKING", note)
        return {"success": True, "status": "COOKING", "reason": "Order approved and sent to kitchen."}
        
    else:
        if order.get("backup_items"):
            # Restore original items
            db.update_order_record_items(order_id, order["backup_items"])
            # Re-deduct original stock
            for item in order["backup_items"]:
                db.update_item_stock(item["item_id"], -item["qty"])
            # Keep original order in COOKING state
            msg = f"Modification rejected. Restored original order. Note: {note}"
            db.update_order_record_status(order_id, "COOKING", msg)
            db.clear_order_backup(order_id)
            return {"success": True, "status": "COOKING", "reason": "Modification rejected. Original order restored to cooking."}
        else:
            db.update_order_record_status(order_id, "REJECTED", note)
            return {"success": True, "status": "REJECTED", "reason": "Order rejected by manager."}
