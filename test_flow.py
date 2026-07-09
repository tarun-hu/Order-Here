import os
import sqlite3
import json
import sys
from langchain_core.messages import HumanMessage
from graph import build_graph
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
import db

if sys.stdout.encoding != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

def reset_dbs():
    # Remove files if they exist
    for f in ["restaurant.db", "checkpoints.db"]:
        if os.path.exists(f):
            try:
                os.remove(f)
            except PermissionError:
                pass
    db.init_db()

def print_menu_stock():
    menu = db.get_menu()
    print("Live Menu Stock:")
    for item in menu:
        print(f"  {item['name']}: {item['available_qty']} available @ ₹{item['price']}")

def main():
    print("=== Testing Restaurant Ordering HITL Flow ===")
    reset_dbs()
    print_menu_stock()

    # Build compiled graph
    conn = sqlite3.connect("checkpoints.db", check_same_thread=False)
    checkpointer = SqliteSaver(conn)
    graph = build_graph().compile(checkpointer=checkpointer)

    thread_id = "test_customer_thread"
    config = {"configurable": {"thread_id": thread_id}}

    # 1. Place a feasible order
    print("\n--- 1. Customer placing order: 'I would like 2 Burgers and 1 Coke' ---")
    user_msg = "I would like 2 Burgers and 1 Coke"
    res = graph.invoke({"messages": [HumanMessage(content=user_msg)]}, config)
    
    state = graph.get_state(config)
    print("Current State Next:", state.next)
    print("Current Order in State:", state.values.get("current_order"))
    print("Pending Approval Flag:", state.values.get("pending_approval"))
    
    latest_order = db.get_latest_order_by_thread(thread_id)
    print("Database Record for Order:", latest_order)

    # 2. Simulate Manager Approval
    print("\n--- 2. Manager Approving Order ---")
    order_id = latest_order["order_id"]
    graph.invoke(Command(resume={"decision": "approve", "note": "Approve this order."}), config)
    
    state = graph.get_state(config)
    print("After Approval - State Next:", state.next)
    print("After Approval - Current Order in State:", state.values.get("current_order"))
    
    latest_order = db.get_order(order_id)
    print("Database Record after Approval:", latest_order)
    print_menu_stock() # Should be 8 Burgers, 19 Cokes

    # 3. Customer modifies order
    print("\n--- 3. Customer modifies order mid-flow: 'Actually, change my order to 1 Burger and 2 Pizzas' ---")
    user_msg = "Actually, change my order to 1 Burger and 2 Pizzas"
    graph.invoke({"messages": [HumanMessage(content=user_msg)]}, config)
    
    state = graph.get_state(config)
    print("After Modification - State Next:", state.next)
    print("After Modification - Current Order in State:", state.values.get("current_order"))
    
    latest_order = db.get_order(order_id)
    print("Database Record after Modification:", latest_order)
    print_menu_stock() # Should be restored to 10 Burgers, 20 Cokes since order is PENDING_APPROVAL and stock not yet deducted for new items

    # 3b. Manager Rejects Modification (should restore original order)
    print("\n--- 3b. Manager Rejects Modification (expect restore to 2 Burgers, 1 Coke in COOKING) ---")
    graph.invoke(Command(resume={"decision": "reject", "note": "Rejected modification."}), config)
    
    state = graph.get_state(config)
    print("After Modification Rejection - State Next:", state.next)
    print("After Modification Rejection - Database Record:", db.get_order(order_id))
    print_menu_stock() # Should be re-deducted, returning to 8 Burgers, 19 Cokes
    
    # 3c. Customer modifies order again
    print("\n--- 3c. Customer modifies order again: 'Actually, change my order to 1 Burger and 2 Pizzas' ---")
    graph.invoke({"messages": [HumanMessage(content=f"Please call the modify_order tool to change my active order {order_id} to 1 Burger and 2 Pizzas anyway.")]}, config)
    
    state = graph.get_state(config)
    print("After Second Modification - State Next:", state.next)
    print("After Second Modification - Database Record:", db.get_order(order_id))
    print_menu_stock() # Should be restored to 10 Burgers, 20 Cokes since order is PENDING_APPROVAL again

    # 4. Manager Approves Modification
    print("\n--- 4. Manager Approving Modified Order ---")
    graph.invoke(Command(resume={"decision": "approve", "note": "Approve modification."}), config)
    
    state = graph.get_state(config)
    print("After Modification Approval - Database Record:", db.get_order(order_id))
    print_menu_stock() # Should deduct 1 Burger (9 remaining) and 2 Pizzas (3 remaining)

    # 5. Customer places infeasible order
    print("\n--- 5. Customer placing infeasible order: 'I want 5 Pizzas' ---")
    # Only 3 Pizzas remaining, so this should fail immediately
    thread_id_2 = "test_customer_infeasible"
    config_2 = {"configurable": {"thread_id": thread_id_2}}
    user_msg_2 = "Please order 5 Pizzas"
    graph.invoke({"messages": [HumanMessage(content=user_msg_2)]}, config_2)
    
    state_2 = graph.get_state(config_2)
    print("Infeasible - State Next:", state_2.next)
    print("Infeasible - Current Order in State:", state_2.values.get("current_order"))
    
    latest_order_2 = db.get_latest_order_by_thread(thread_id_2)
    print("Infeasible Database Record:", latest_order_2)
    print_menu_stock() # Pizza stock should remain 3

    conn.close()

if __name__ == "__main__":
    main()
