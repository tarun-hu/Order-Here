import os
import sqlite3
from typing import Literal
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from dotenv import load_dotenv

import db
import tools
from graph import build_graph
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env"))

app = FastAPI(title="Restaurant Ordering System with HITL")

# Initialize database on startup
db.init_db()

# Initialize LangGraph checkpointer and compiled graph
conn = sqlite3.connect("checkpoints.db", check_same_thread=False)
checkpointer = SqliteSaver(conn)
graph = build_graph().compile(checkpointer=checkpointer)

templates = Jinja2Templates(directory="templates")

class CustomerMessage(BaseModel):
    text: str

class ManagerDecision(BaseModel):
    decision: Literal["approve", "reject"]
    note: str = ""

class MenuItemAddPayload(BaseModel):
    name: str
    price: float
    available_qty: int

class MenuItemEditPayload(BaseModel):
    name: str
    price: float
    available_qty: int

@app.get("/customer/{thread_id}", response_class=HTMLResponse)
async def customer_ui(request: Request, thread_id: str):
    return templates.TemplateResponse(request=request, name="customer.html", context={"thread_id": thread_id})

@app.post("/customer/{thread_id}/message")
async def send_customer_message(thread_id: str, message: CustomerMessage):
    from langchain_core.messages import HumanMessage, AIMessage
    
    config = {"configurable": {"thread_id": thread_id}}
    
    try:
        # Run graph turn
        graph.invoke({"messages": [HumanMessage(content=message.text)]}, config)
        
        state = graph.get_state(config)
        is_pending = "manager_review" in state.next or state.values.get("pending_approval", False)
        
        assistant_reply = ""
        for msg in reversed(state.values.get("messages", [])):
            if isinstance(msg, AIMessage) and msg.content:
                assistant_reply = msg.content
                break
                
        return {
            "status": "pending_manager_approval" if is_pending else "active",
            "reply": assistant_reply
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/customer/{thread_id}/status")
async def get_customer_order_status(thread_id: str):
    order = db.get_latest_order_by_thread(thread_id)
    if not order:
        return {}
        
    resolved_items = []
    for item in order["items"]:
        m_item = db.get_menu_item_by_id(item["item_id"])
        item_name = m_item["name"] if m_item else f"Unknown ({item['item_id']})"
        resolved_items.append({
            "item_id": item["item_id"],
            "name": item_name,
            "qty": item["qty"]
        })
        
    return {
        "order_id": order["order_id"],
        "status": order["status"],
        "items": resolved_items,
        "manager_note": order["manager_note"]
    }

@app.get("/manager", response_class=HTMLResponse)
async def manager_ui(request: Request):
    return templates.TemplateResponse(request=request, name="manager.html")

@app.get("/api/manager/pending")
async def api_pending_orders():
    return db.get_pending_orders()

@app.get("/api/manager/inventory")
async def api_manager_inventory():
    return db.get_menu()

@app.get("/api/manager/history")
async def api_manager_history():
    return db.get_completed_orders()

@app.post("/manager/{order_id}/decision")
async def submit_manager_decision(order_id: str, decision_payload: ManagerDecision):
    order = db.get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
        
    thread_id = order["customer_thread_id"]
    config = {"configurable": {"thread_id": thread_id}}
    
    try:
        state = graph.get_state(config)
        if "manager_review" in state.next:
            # Resume graph with decision
            graph.invoke(
                Command(resume={"decision": decision_payload.decision, "note": decision_payload.note}),
                config
            )
        else:
            # Fallback: Directly update database status without graph resume
            # (e.g. if the customer sent another message and cleared the checkpoint interrupt)
            tools.update_order_status.func(
                order_id=order_id,
                decision=decision_payload.decision,
                note=decision_payload.note
            )
            
    except Exception as e:
        # Fallback: Directly update database status if graph invoke fails (e.g., API timeout or error)
        try:
            tools.update_order_status.func(
                order_id=order_id,
                decision=decision_payload.decision,
                note=decision_payload.note
            )
        except Exception as fallback_err:
            raise HTTPException(status_code=500, detail=f"Failed to process decision: {str(e)}. Fallback failed: {str(fallback_err)}")
            
    # Read final status
    updated_order = db.get_order(order_id)
    if not updated_order:
        raise HTTPException(status_code=404, detail="Order not found after update")
        
    if updated_order["status"] in ["COOKING", "APPROVED"]:
        return {"success": True, "status": "COOKING"}
    elif updated_order["status"] == "REJECTED":
        return {"success": True, "status": "REJECTED"}
    else:
        return {
            "success": False,
            "status": updated_order["status"],
            "reason": updated_order.get("manager_note") or "Order is infeasible."
        }

@app.get("/api/manager/cooking")
async def api_cooking_orders():
    return db.get_active_cooking_orders()

@app.post("/manager/{order_id}/complete")
async def complete_manager_order(order_id: str):
    order = db.get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    db.update_order_record_status(order_id, "COMPLETED")
    return {"success": True, "status": "COMPLETED"}

@app.post("/api/manager/menu/add")
async def api_add_menu_item(payload: MenuItemAddPayload):
    try:
        item_id = db.add_menu_item(payload.name, payload.price, payload.available_qty)
        return {"success": True, "item_id": item_id}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.post("/api/manager/menu/edit/{item_id}")
async def api_edit_menu_item(item_id: int, payload: MenuItemEditPayload):
    try:
        db.update_menu_item(item_id, payload.name, payload.price, payload.available_qty)
        return {"success": True}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.delete("/api/manager/menu/delete/{item_id}")
async def api_delete_menu_item(item_id: int):
    try:
        db.delete_menu_item(item_id)
        return {"success": True}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
