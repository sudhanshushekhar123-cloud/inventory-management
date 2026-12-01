import math
import threading
from datetime import datetime, timedelta
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from typing import List, Optional
from pydantic import BaseModel
from mock_data import inventory_items, orders, demand_forecasts, backlog_items, spending_summary, monthly_spending, category_spending, recent_transactions, purchase_orders, restocking_orders

app = FastAPI(title="Factory Inventory Management System")

# Quarter mapping for date filtering
QUARTER_MAP = {
    'Q1-2025': ['2025-01', '2025-02', '2025-03'],
    'Q2-2025': ['2025-04', '2025-05', '2025-06'],
    'Q3-2025': ['2025-07', '2025-08', '2025-09'],
    'Q4-2025': ['2025-10', '2025-11', '2025-12']
}

def filter_by_month(items: list, month: Optional[str]) -> list:
    """Filter items by month/quarter based on order_date field"""
    if not month or month == 'all':
        return items

    if month.startswith('Q'):
        # Handle quarters
        if month in QUARTER_MAP:
            months = QUARTER_MAP[month]
            return [item for item in items if any(m in item.get('order_date', '') for m in months)]
    else:
        # Direct month match
        return [item for item in items if month in item.get('order_date', '')]

    return items

def apply_filters(items: list, warehouse: Optional[str] = None, category: Optional[str] = None,
                 status: Optional[str] = None) -> list:
    """Apply common filters to a list of items"""
    filtered = items

    if warehouse and warehouse != 'all':
        filtered = [item for item in filtered if item.get('warehouse') == warehouse]

    if category and category != 'all':
        filtered = [item for item in filtered if item.get('category', '').lower() == category.lower()]

    if status and status != 'all':
        filtered = [item for item in filtered if item.get('status', '').lower() == status.lower()]

    return filtered

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Data models
class InventoryItem(BaseModel):
    id: str
    sku: str
    name: str
    category: str
    warehouse: str
    quantity_on_hand: int
    reorder_point: int
    unit_cost: float
    location: str
    last_updated: str

class Order(BaseModel):
    id: str
    order_number: str
    customer: str
    items: List[dict]
    status: str
    order_date: str
    expected_delivery: str
    total_value: float
    actual_delivery: Optional[str] = None
    warehouse: Optional[str] = None
    category: Optional[str] = None

class DemandForecast(BaseModel):
    id: str
    item_sku: str
    item_name: str
    current_demand: int
    forecasted_demand: int
    trend: str
    period: str
    unit_cost: float
    lead_time_days: int

class BacklogItem(BaseModel):
    id: str
    order_id: str
    item_sku: str
    item_name: str
    quantity_needed: int
    quantity_available: int
    days_delayed: int
    priority: str
    has_purchase_order: Optional[bool] = False

class PurchaseOrder(BaseModel):
    id: str
    backlog_item_id: str
    supplier_name: str
    quantity: int
    unit_cost: float
    expected_delivery_date: str
    status: str
    created_date: str
    notes: Optional[str] = None

class CreatePurchaseOrderRequest(BaseModel):
    backlog_item_id: str
    supplier_name: str
    quantity: int
    unit_cost: float
    expected_delivery_date: str
    notes: Optional[str] = None

class RestockingRecommendation(BaseModel):
    item_sku: str
    item_name: str
    trend: str
    forecasted_demand: int
    unit_cost: float
    recommended_quantity: int
    line_total: float
    lead_time_days: int

class RestockingPlan(BaseModel):
    budget: float
    items: List[RestockingRecommendation]
    total_cost: float
    remaining_budget: float

class RestockingOrderItem(BaseModel):
    item_sku: str
    quantity: int

# Upper bound for any restocking budget (USD). It keeps cent conversion well inside
# integer range; without it a value such as 1e308 overflows and returns a 500.
MAX_RESTOCKING_BUDGET = 10_000_000

class CreateRestockingOrderRequest(BaseModel):
    # Range is checked in the route, not with Field(allow_inf_nan=False): FastAPI's
    # default 422 response echoes the rejected input, and NaN/Infinity cannot be
    # written as JSON, so that path turns into a 500.
    budget: float
    items: List[RestockingOrderItem]

class RestockingOrderLine(BaseModel):
    item_sku: str
    item_name: str
    quantity: int
    unit_cost: float
    line_total: float
    lead_time_days: int

class RestockingOrder(BaseModel):
    id: str
    created_at: str
    items: List[RestockingOrderLine]
    total_cost: float
    budget: float
    lead_time_days: int
    expected_delivery: str
    status: str

# Restocking helpers
# Money is handled in integer cents so that summing many line totals cannot
# drift through floating-point rounding (e.g. 0.1 + 0.2 != 0.3).
def to_cents(amount: float) -> int:
    return int(round(amount * 100))

def from_cents(cents: int) -> float:
    return round(cents / 100, 2)

restocking_orders_lock = threading.Lock()

# Lower rank is restocked first: growing demand is the most urgent to cover.
TREND_PRIORITY = {'increasing': 0, 'stable': 1, 'decreasing': 2}

def build_restocking_plan(budget: float) -> dict:
    """Recommend forecast items to restock within a budget.

    Items are ranked by trend (increasing, stable, decreasing), then by expected
    demand growth (largest first), then by SKU so the order is deterministic.
    Each item is offered its full 30-day forecast quantity, or as many units as
    the remaining budget allows. An item that only partly fits does not stop the
    walk: a cheaper item further down the list may still fit in what is left.
    """
    ranked = sorted(
        demand_forecasts,
        key=lambda f: (
            TREND_PRIORITY.get(f['trend'], len(TREND_PRIORITY)),
            -(f['forecasted_demand'] - f['current_demand']),
            f['item_sku'],
        ),
    )

    budget_cents = to_cents(budget)
    remaining_cents = budget_cents
    items = []
    for forecast in ranked:
        unit_cents = to_cents(forecast['unit_cost'])
        if unit_cents <= 0:
            continue
        quantity = min(forecast['forecasted_demand'], remaining_cents // unit_cents)
        if quantity <= 0:
            continue
        line_cents = quantity * unit_cents
        remaining_cents -= line_cents
        items.append({
            'item_sku': forecast['item_sku'],
            'item_name': forecast['item_name'],
            'trend': forecast['trend'],
            'forecasted_demand': forecast['forecasted_demand'],
            'unit_cost': forecast['unit_cost'],
            'recommended_quantity': quantity,
            'line_total': from_cents(line_cents),
            'lead_time_days': forecast['lead_time_days'],
        })

    return {
        'budget': from_cents(budget_cents),
        'items': items,
        'total_cost': from_cents(budget_cents - remaining_cents),
        'remaining_budget': from_cents(remaining_cents),
    }

# API endpoints
@app.get("/")
def root():
    return {"message": "Factory Inventory Management System API", "version": "1.0.0"}

@app.get("/api/inventory", response_model=List[InventoryItem])
def get_inventory(
    warehouse: Optional[str] = None,
    category: Optional[str] = None
):
    """Get all inventory items with optional filtering"""
    return apply_filters(inventory_items, warehouse, category)

@app.get("/api/inventory/{item_id}", response_model=InventoryItem)
def get_inventory_item(item_id: str):
    """Get a specific inventory item"""
    item = next((item for item in inventory_items if item["id"] == item_id), None)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    return item

@app.get("/api/orders", response_model=List[Order])
def get_orders(
    warehouse: Optional[str] = None,
    category: Optional[str] = None,
    status: Optional[str] = None,
    month: Optional[str] = None
):
    """Get all orders with optional filtering"""
    filtered_orders = apply_filters(orders, warehouse, category, status)
    filtered_orders = filter_by_month(filtered_orders, month)
    return filtered_orders

@app.get("/api/orders/{order_id}", response_model=Order)
def get_order(order_id: str):
    """Get a specific order"""
    order = next((order for order in orders if order["id"] == order_id), None)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return order

@app.get("/api/demand", response_model=List[DemandForecast])
def get_demand_forecasts():
    """Get demand forecasts"""
    return demand_forecasts

@app.get("/api/backlog", response_model=List[BacklogItem])
def get_backlog():
    """Get backlog items with purchase order status"""
    # Add has_purchase_order flag to each backlog item
    result = []
    for item in backlog_items:
        item_dict = dict(item)
        # Check if this backlog item has a purchase order
        has_po = any(po["backlog_item_id"] == item["id"] for po in purchase_orders)
        item_dict["has_purchase_order"] = has_po
        result.append(item_dict)
    return result

@app.get("/api/restocking/recommendations", response_model=RestockingPlan)
def get_restocking_recommendations(
    budget: float = Query(..., ge=0, le=MAX_RESTOCKING_BUDGET, allow_inf_nan=False)
):
    """Recommend demand-forecast items to restock within the given budget (USD)"""
    return build_restocking_plan(budget)

@app.get("/api/restocking-orders", response_model=List[RestockingOrder])
def get_restocking_orders():
    """Get submitted restocking orders, newest first"""
    return list(reversed(restocking_orders))

@app.post("/api/restocking-orders", response_model=RestockingOrder, status_code=201)
def create_restocking_order(request: CreateRestockingOrderRequest):
    """Submit a restocking order. Prices and lead times come from server data, not the client."""
    # isfinite first: NaN compares false with everything, so it would pass the range checks
    if not math.isfinite(request.budget):
        raise HTTPException(status_code=400, detail="Budget must be a finite number")
    if request.budget < 0:
        raise HTTPException(status_code=400, detail="Budget cannot be negative")
    if request.budget > MAX_RESTOCKING_BUDGET:
        raise HTTPException(status_code=400, detail=f"Budget cannot exceed {MAX_RESTOCKING_BUDGET}")
    if not request.items:
        raise HTTPException(status_code=400, detail="Order must contain at least one item")

    forecasts_by_sku = {f['item_sku']: f for f in demand_forecasts}
    seen_skus = set()
    lines = []
    total_cents = 0
    for item in request.items:
        forecast = forecasts_by_sku.get(item.item_sku)
        if forecast is None:
            raise HTTPException(status_code=400, detail=f"Unknown item SKU: {item.item_sku}")
        if item.item_sku in seen_skus:
            raise HTTPException(status_code=400, detail=f"Item SKU listed more than once: {item.item_sku}")
        seen_skus.add(item.item_sku)
        if item.quantity < 1:
            raise HTTPException(status_code=400, detail=f"Quantity for {item.item_sku} must be at least 1")
        if item.quantity > forecast['forecasted_demand']:
            raise HTTPException(
                status_code=400,
                detail=f"Quantity for {item.item_sku} exceeds its 30-day forecast of {forecast['forecasted_demand']}",
            )

        line_cents = item.quantity * to_cents(forecast['unit_cost'])
        total_cents += line_cents
        lines.append({
            'item_sku': item.item_sku,
            'item_name': forecast['item_name'],
            'quantity': item.quantity,
            'unit_cost': forecast['unit_cost'],
            'line_total': from_cents(line_cents),
            'lead_time_days': forecast['lead_time_days'],
        })

    # The budget comes from the client, so this check catches mismatches between the
    # submitted items and the budget the user chose; it is not a spending control.
    if total_cents > to_cents(request.budget):
        raise HTTPException(
            status_code=400,
            detail=f"Order total {from_cents(total_cents):.2f} exceeds budget {request.budget:.2f}",
        )

    # The whole order arrives together, so it waits for its slowest item.
    lead_time_days = max(line['lead_time_days'] for line in lines)
    created_at = datetime.now().replace(microsecond=0)
    # FastAPI runs sync routes in a thread pool, so two requests can arrive together.
    # Picking the next id and appending must happen as one step or both get the same id.
    with restocking_orders_lock:
        order = {
            'id': f"RST-{len(restocking_orders) + 1:04d}",
            'created_at': created_at.isoformat(),
            'items': lines,
            'total_cost': from_cents(total_cents),
            'budget': round(request.budget, 2),
            'lead_time_days': lead_time_days,
            'expected_delivery': (created_at + timedelta(days=lead_time_days)).isoformat(),
            'status': 'Submitted',
        }
        restocking_orders.append(order)
    return order

@app.get("/api/dashboard/summary")
def get_dashboard_summary(
    warehouse: Optional[str] = None,
    category: Optional[str] = None,
    status: Optional[str] = None,
    month: Optional[str] = None
):
    """Get summary statistics for dashboard with optional filtering"""
    # Filter inventory
    filtered_inventory = apply_filters(inventory_items, warehouse, category)

    # Filter orders
    filtered_orders = apply_filters(orders, warehouse, category, status)
    filtered_orders = filter_by_month(filtered_orders, month)

    total_inventory_value = sum(item["quantity_on_hand"] * item["unit_cost"] for item in filtered_inventory)
    low_stock_items = len([item for item in filtered_inventory if item["quantity_on_hand"] <= item["reorder_point"]])
    pending_orders = len([order for order in filtered_orders if order["status"] in ["Processing", "Backordered"]])
    total_backlog_items = len(backlog_items)

    return {
        "total_inventory_value": round(total_inventory_value, 2),
        "low_stock_items": low_stock_items,
        "pending_orders": pending_orders,
        "total_backlog_items": total_backlog_items,
        "total_orders_value": sum(order["total_value"] for order in filtered_orders)
    }

@app.get("/api/spending/summary")
def get_spending_summary():
    """Get spending summary statistics"""
    return spending_summary

@app.get("/api/spending/monthly")
def get_monthly_spending():
    """Get monthly spending breakdown"""
    return monthly_spending

@app.get("/api/spending/categories")
def get_category_spending():
    """Get spending by category"""
    return category_spending

@app.get("/api/spending/transactions")
def get_recent_transactions():
    """Get recent transactions"""
    return recent_transactions

class QuarterlyReport(BaseModel):
    quarter: str
    total_orders: int
    total_revenue: float
    delivered_orders: int
    avg_order_value: float
    fulfillment_rate: float

class MonthlyTrend(BaseModel):
    month: str
    order_count: int
    revenue: float
    delivered_count: int

def order_year_month(order: dict) -> Optional[tuple]:
    """Return (year, month) from an order's ISO order_date, or None if it is missing or malformed."""
    order_date = order.get('order_date') or ''
    try:
        return int(order_date[0:4]), int(order_date[5:7])
    except ValueError:
        return None

def filtered_report_orders(warehouse, category, status, month) -> list:
    """Orders narrowed by the same global filters /api/orders accepts, so reports match the filter bar."""
    result = apply_filters(orders, warehouse, category, status)
    return filter_by_month(result, month)

@app.get("/api/reports/quarterly", response_model=List[QuarterlyReport])
def get_quarterly_reports(
    warehouse: Optional[str] = None,
    category: Optional[str] = None,
    status: Optional[str] = None,
    month: Optional[str] = None
):
    """Get quarterly performance reports with optional filtering"""
    quarters = {}

    for order in filtered_report_orders(warehouse, category, status, month):
        year_month = order_year_month(order)
        if year_month is None:
            continue
        year, month_number = year_month
        # Derive the quarter from the date itself, so orders from any year are counted
        # (the earlier version only recognised 2025 and silently dropped everything else).
        quarter_number = (month_number - 1) // 3 + 1
        key = (year, quarter_number)

        if key not in quarters:
            quarters[key] = {
                'quarter': f"Q{quarter_number}-{year}",
                'total_orders': 0,
                'total_revenue': 0.0,
                'delivered_orders': 0,
            }

        quarters[key]['total_orders'] += 1
        quarters[key]['total_revenue'] += order.get('total_value', 0)
        if order.get('status') == 'Delivered':
            quarters[key]['delivered_orders'] += 1

    result = []
    # Sort by (year, quarter) numerically: sorting the 'Q1-2025' label as text would put
    # Q1-2026 before Q2-2025.
    for key in sorted(quarters):
        data = quarters[key]
        total = data['total_orders']
        # Round money here so float noise (e.g. 7551977.410000001) never reaches the UI.
        data['total_revenue'] = round(data['total_revenue'], 2)
        data['avg_order_value'] = round(data['total_revenue'] / total, 2)
        data['fulfillment_rate'] = round(data['delivered_orders'] / total * 100, 1)
        result.append(data)
    return result

@app.get("/api/reports/monthly-trends", response_model=List[MonthlyTrend])
def get_monthly_trends(
    warehouse: Optional[str] = None,
    category: Optional[str] = None,
    status: Optional[str] = None,
    month: Optional[str] = None
):
    """Get month-over-month trends with optional filtering"""
    months = {}

    for order in filtered_report_orders(warehouse, category, status, month):
        year_month = order_year_month(order)
        if year_month is None:
            continue
        key = f"{year_month[0]:04d}-{year_month[1]:02d}"

        if key not in months:
            months[key] = {
                'month': key,
                'order_count': 0,
                'revenue': 0.0,
                'delivered_count': 0
            }

        months[key]['order_count'] += 1
        months[key]['revenue'] += order.get('total_value', 0)
        if order.get('status') == 'Delivered':
            months[key]['delivered_count'] += 1

    result = sorted(months.values(), key=lambda x: x['month'])
    for data in result:
        data['revenue'] = round(data['revenue'], 2)
    return result

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8001)
