"""
Tests for restocking API endpoints (recommendations and restocking orders).
"""
from datetime import datetime, timedelta

import pytest

import mock_data


@pytest.fixture(autouse=True)
def clear_restocking_orders():
    """Keep tests independent: submitted orders live in a shared in-memory list."""
    mock_data.restocking_orders.clear()
    yield
    mock_data.restocking_orders.clear()


def full_plan_cost():
    """Cost of every forecast item at its full 30-day forecast quantity."""
    return round(sum(f["forecasted_demand"] * f["unit_cost"] for f in mock_data.demand_forecasts), 2)


class TestRestockingRecommendations:
    """Test suite for GET /api/restocking/recommendations."""

    def test_recommendations_structure(self, client):
        """Test that the plan and its items have the expected fields and types."""
        response = client.get("/api/restocking/recommendations?budget=50000")
        assert response.status_code == 200

        data = response.json()
        for field in ["budget", "items", "total_cost", "remaining_budget"]:
            assert field in data
        assert isinstance(data["items"], list)
        assert len(data["items"]) > 0

        for item in data["items"]:
            for field in [
                "item_sku", "item_name", "trend", "forecasted_demand", "unit_cost",
                "recommended_quantity", "line_total", "lead_time_days",
            ]:
                assert field in item
            assert isinstance(item["recommended_quantity"], int)
            assert isinstance(item["lead_time_days"], int)
            assert item["trend"] in ["increasing", "stable", "decreasing"]

    def test_zero_budget_returns_no_items(self, client):
        """Test that a budget of 0 recommends nothing."""
        response = client.get("/api/restocking/recommendations?budget=0")
        assert response.status_code == 200

        data = response.json()
        assert data["items"] == []
        assert data["total_cost"] == 0
        assert data["remaining_budget"] == 0

    def test_full_budget_includes_all_items(self, client):
        """Test that a large budget covers every forecast item at full forecast quantity."""
        response = client.get("/api/restocking/recommendations?budget=200000")
        assert response.status_code == 200

        data = response.json()
        assert len(data["items"]) == len(mock_data.demand_forecasts)
        for item in data["items"]:
            assert item["recommended_quantity"] == item["forecasted_demand"]
        assert abs(data["total_cost"] - full_plan_cost()) < 0.01

    def test_mid_budget_prioritises_increasing_trend(self, client):
        """Test that increasing items are filled first, by growth then SKU."""
        response = client.get("/api/restocking/recommendations?budget=20000")
        assert response.status_code == 200

        items = response.json()["items"]
        # FLT-405 and WDG-001 both grow by 150 units (SKU breaks the tie),
        # GSK-203 grows by 100 and only partly fits in what is left.
        assert [i["item_sku"] for i in items[:3]] == ["FLT-405", "WDG-001", "GSK-203"]
        assert items[0]["recommended_quantity"] == items[0]["forecasted_demand"]
        assert items[1]["recommended_quantity"] == items[1]["forecasted_demand"]
        assert 0 < items[2]["recommended_quantity"] < items[2]["forecasted_demand"]

    def test_trend_order_is_respected(self, client):
        """Test that no stable or decreasing item comes before an increasing one."""
        response = client.get("/api/restocking/recommendations?budget=200000")
        rank = {"increasing": 0, "stable": 1, "decreasing": 2}
        ranks = [rank[i["trend"]] for i in response.json()["items"]]
        assert ranks == sorted(ranks)

    def test_partial_fit_continues_to_cheaper_items(self, client):
        """Test that an item that does not fit is skipped and a cheaper later item is used."""
        # Covers FLT-405 in full (7,837.50) with 20.00 left: WDG-001 (24.99) cannot fit,
        # but one GSK-203 (12.75) can.
        response = client.get("/api/restocking/recommendations?budget=7857.50")
        assert response.status_code == 200

        items = {i["item_sku"]: i for i in response.json()["items"]}
        assert items["FLT-405"]["recommended_quantity"] == 950
        assert "WDG-001" not in items
        assert items["GSK-203"]["recommended_quantity"] == 1

    @pytest.mark.parametrize("budget", [0, 1000, 20000, 55555.55, 101000, 200000])
    def test_total_never_exceeds_budget(self, client, budget):
        """Test the budget calculation: totals add up and never exceed the budget."""
        response = client.get(f"/api/restocking/recommendations?budget={budget}")
        data = response.json()

        line_sum = sum(i["line_total"] for i in data["items"])
        assert abs(line_sum - data["total_cost"]) < 0.01
        assert data["total_cost"] <= data["budget"] + 0.001
        assert abs(data["remaining_budget"] - (data["budget"] - data["total_cost"])) < 0.01
        for item in data["items"]:
            assert abs(item["line_total"] - item["recommended_quantity"] * item["unit_cost"]) < 0.01
            assert 0 < item["recommended_quantity"] <= item["forecasted_demand"]

    def test_negative_budget_rejected(self, client):
        """Test that a negative budget fails validation."""
        response = client.get("/api/restocking/recommendations?budget=-1")
        assert response.status_code == 422

    @pytest.mark.parametrize("budget", ["inf", "nan", "1e308", "10000001"])
    def test_non_finite_or_huge_budget_rejected(self, client, budget):
        """Test that infinite, NaN or very large budgets fail validation instead of erroring."""
        response = client.get(f"/api/restocking/recommendations?budget={budget}")
        assert response.status_code == 422

    def test_missing_budget_rejected(self, client):
        """Test that the budget parameter is required."""
        response = client.get("/api/restocking/recommendations")
        assert response.status_code == 422


class TestRestockingOrders:
    """Test suite for POST and GET /api/restocking-orders."""

    def test_no_orders_initially(self, client):
        """Test that the order list starts empty."""
        response = client.get("/api/restocking-orders")
        assert response.status_code == 200
        assert response.json() == []

    def test_create_order_from_recommendations(self, client):
        """Test submitting the recommended plan creates an order."""
        plan = client.get("/api/restocking/recommendations?budget=20000").json()
        payload = {
            "budget": plan["budget"],
            "items": [
                {"item_sku": i["item_sku"], "quantity": i["recommended_quantity"]}
                for i in plan["items"]
            ],
        }

        response = client.post("/api/restocking-orders", json=payload)
        assert response.status_code == 201

        order = response.json()
        assert order["id"] == "RST-0001"
        assert order["status"] == "Submitted"
        assert len(order["items"]) == len(plan["items"])
        assert abs(order["total_cost"] - plan["total_cost"]) < 0.01

    def test_order_uses_server_prices(self, client):
        """Test that line totals are priced from forecast data."""
        payload = {"budget": 1000, "items": [{"item_sku": "WDG-001", "quantity": 10}]}
        order = client.post("/api/restocking-orders", json=payload).json()

        line = order["items"][0]
        assert line["item_name"] == "Industrial Widget Type A"
        assert line["unit_cost"] == 24.99
        assert abs(line["line_total"] - 249.90) < 0.01
        assert abs(order["total_cost"] - 249.90) < 0.01

    def test_order_lead_time_is_longest_item(self, client):
        """Test that the order lead time is its slowest item's lead time."""
        payload = {
            "budget": 5000,
            "items": [
                {"item_sku": "FLT-405", "quantity": 10},  # 7 days
                {"item_sku": "MTR-304", "quantity": 1},   # 14 days
                {"item_sku": "PSU-501", "quantity": 5},   # 9 days
            ],
        }
        order = client.post("/api/restocking-orders", json=payload).json()
        assert order["lead_time_days"] == 14

    def test_order_expected_delivery_calculation(self, client):
        """Test that expected delivery is the creation time plus the lead time."""
        payload = {"budget": 1000, "items": [{"item_sku": "VLV-506", "quantity": 2}]}
        order = client.post("/api/restocking-orders", json=payload).json()

        created = datetime.fromisoformat(order["created_at"])
        expected = datetime.fromisoformat(order["expected_delivery"])
        assert expected - created == timedelta(days=order["lead_time_days"])
        assert order["lead_time_days"] == 12

    def test_created_orders_listed_newest_first(self, client):
        """Test that submitted orders appear in the list, newest first."""
        for sku in ["WDG-001", "GSK-203"]:
            response = client.post(
                "/api/restocking-orders",
                json={"budget": 1000, "items": [{"item_sku": sku, "quantity": 1}]},
            )
            assert response.status_code == 201

        orders = client.get("/api/restocking-orders").json()
        assert [o["id"] for o in orders] == ["RST-0002", "RST-0001"]
        assert orders[0]["items"][0]["item_sku"] == "GSK-203"

    @pytest.mark.parametrize(
        "payload, message",
        [
            ({"budget": 1000, "items": []}, "at least one item"),
            ({"budget": 1000, "items": [{"item_sku": "NOPE-000", "quantity": 1}]}, "unknown item sku"),
            ({"budget": 1000, "items": [{"item_sku": "WDG-001", "quantity": 0}]}, "at least 1"),
            ({"budget": 100000, "items": [{"item_sku": "WDG-001", "quantity": 451}]}, "exceeds its 30-day forecast"),
            ({"budget": 100, "items": [{"item_sku": "MTR-304", "quantity": 1}]}, "exceeds budget"),
            ({"budget": -5, "items": [{"item_sku": "WDG-001", "quantity": 1}]}, "negative"),
            (
                {"budget": 1000, "items": [
                    {"item_sku": "WDG-001", "quantity": 1},
                    {"item_sku": "WDG-001", "quantity": 2},
                ]},
                "more than once",
            ),
        ],
    )
    def test_invalid_orders_rejected(self, client, payload, message):
        """Test that invalid orders return 400 with a helpful message and are not stored."""
        response = client.post("/api/restocking-orders", json=payload)
        assert response.status_code == 400
        assert message in response.json()["detail"].lower()

        assert client.get("/api/restocking-orders").json() == []

    @pytest.mark.parametrize(
        "budget, message",
        [("NaN", "finite"), ("Infinity", "finite"), ("1e308", "cannot exceed")],
    )
    def test_order_non_finite_or_huge_budget_rejected(self, client, budget, message):
        """Test that NaN, Infinity or very large order budgets return 400, not a 500."""
        # Sent as raw text: NaN and Infinity are not valid JSON, so json= cannot encode them
        body = '{"budget": %s, "items": [{"item_sku": "WDG-001", "quantity": 1}]}' % budget
        response = client.post(
            "/api/restocking-orders",
            content=body,
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 400
        assert message in response.json()["detail"].lower()
        assert client.get("/api/restocking-orders").json() == []

    def test_malformed_order_body_rejected(self, client):
        """Test that a body with the wrong types fails validation."""
        response = client.post(
            "/api/restocking-orders",
            json={"budget": "lots", "items": [{"item_sku": "WDG-001"}]},
        )
        assert response.status_code == 422
