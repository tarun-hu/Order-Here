import os
import json
from typing import Annotated, TypedDict
from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
from langchain_core.messages import SystemMessage, HumanMessage, AIMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import StateGraph, START, END
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import interrupt

import db
import tools

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env"))
NVIDIA_API_KEY = os.getenv("NVIDIA_API_KEY")

class OrderState(TypedDict):
    messages: Annotated[list, add_messages]
    current_order: dict | None
    pending_approval: bool

def get_llm():
    return ChatOpenAI(
        base_url="https://integrate.api.nvidia.com/v1",
        api_key=NVIDIA_API_KEY,
        model="openai/gpt-oss-120b",
        temperature=0.2
        
    )   

def agent_node(state: OrderState, config: RunnableConfig):
    llm = get_llm()
    agent_tools = [
        tools.check_item_availability,
        tools.check_order_feasibility,
        tools.create_order,
        tools.modify_order,
        tools.get_order_status
    ]
    llm_with_tools = llm.bind_tools(agent_tools)
    
    sys_prompt = (
        "You are an AI waiter for a restaurant. Assist customers with their orders.\n"
        "Available Menu:\n"
        "- Burger (₹199)\n"
        "- Pizza (₹399)\n"
        "- Fries (₹99)\n"
        "- Coke (₹39)\n"
        "- Salad (₹149)\n\n"
        "Role Instructions:\n"
        "1. Check item availability or order feasibility before finalizing orders.\n"
        "2. To place an order, call create_order with items: name and qty.\n"
        "3. Inform customers that all orders require manager approval.\n"
        "4. If they want to check status, call get_order_status.\n"
        "5. If they want to modify an order, call modify_order with order_id and new_items.\n"
        "6. Do not fabricate menu items. Respond politely and concisely."
    )
    
    system_contents = [sys_prompt]
    other_messages = []
    for msg in state.get("messages", []):
        if isinstance(msg, SystemMessage):
            system_contents.append(msg.content)
        else:
            other_messages.append(msg)
            
    messages = [SystemMessage(content="\n\n".join(system_contents))] + other_messages
    response = llm_with_tools.invoke(messages, config)
    return {"messages": [response]}

def process_tool_outputs(state: OrderState):
    current_order = state.get("current_order")
    pending_approval = False
    
    for msg in reversed(state.get("messages", [])):
        if isinstance(msg, ToolMessage):
            if msg.name in ["create_order", "modify_order"]:
                try:
                    data = json.loads(msg.content)
                    if isinstance(data, dict) and "order_id" in data:
                        order_id = data["order_id"]
                        status = data.get("status")
                        if status == "PENDING_APPROVAL":
                            current_order = {"order_id": order_id, "status": status}
                            pending_approval = True
                        elif status == "REJECTED_INFEASIBLE":
                            current_order = {"order_id": order_id, "status": status}
                            pending_approval = False
                except Exception:
                    pass
            break
            
    return {
        "current_order": current_order,
        "pending_approval": pending_approval
    }

def manager_review_node(state: OrderState):
    if not state.get("pending_approval") or not state.get("current_order"):
        return {}
        
    order_id = state["current_order"]["order_id"]
    
    decision_payload = interrupt({
        "order_id": order_id,
        "reason": "Waiting for manager approval."
    })
    
    decision = decision_payload.get("decision")
    note = decision_payload.get("note", "")
    
    result = tools.update_order_status.func(
        order_id=order_id,
        decision=decision,
        note=note
    )
    
    updated_order = db.get_order(order_id)
    new_status = updated_order["status"] if updated_order else "REJECTED"
        
    msg_text = f"Manager decision: {decision.upper()} for order {order_id}."
    if note:
        msg_text += f" Note: {note}"
    if not result.get("success"):
        msg_text += f" Error: {result.get('reason')}"
        
    return {
        "current_order": {
            "order_id": order_id,
            "status": new_status
        },
        "pending_approval": False,
        "messages": [SystemMessage(content=msg_text)]
    }

def should_continue(state: OrderState):
    last_message = state["messages"][-1]
    if isinstance(last_message, AIMessage) and last_message.tool_calls:
        return "tools"
    return END

def post_tool_route(state: OrderState):
    if state.get("pending_approval"):
        return "manager_review"
    return "agent"

def build_graph():
    workflow = StateGraph(OrderState)
    
    workflow.add_node("agent", agent_node)
    workflow.add_node("tools", ToolNode([
        tools.check_item_availability,
        tools.check_order_feasibility,
        tools.create_order,
        tools.modify_order,
        tools.get_order_status
    ]))
    workflow.add_node("process_tool_outputs", process_tool_outputs)
    workflow.add_node("manager_review", manager_review_node)
    
    workflow.add_edge(START, "agent")
    workflow.add_conditional_edges(
        "agent",
        should_continue,
        {
            "tools": "tools",
            END: END
        }
    )
    workflow.add_edge("tools", "process_tool_outputs")
    workflow.add_conditional_edges(
        "process_tool_outputs",
        post_tool_route,
        {
            "manager_review": "manager_review",
            "agent": "agent"
        }
    )
    workflow.add_edge("manager_review", "agent")
    
    return workflow
