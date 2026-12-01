"""
Tests for report API endpoints (quarterly performance and monthly trends).
"""
import pytest


def orders_for(client, query=""):
    """All orders matching a filter query, as the Orders page would see them."""
    return client.get(f"/api/orders{query}").json()


class TestQuarterlyReports:
    """Test suite for GET /api/reports/quarterly."""

    def test_get_quarterly_reports(self, client):
        """Test the quarterly report structure and types."""
        response = client.get("/api/reports/quarterly")
        assert response.status_code == 200

        data = response.json()
        assert isinstance(data, list)
        assert len(data) == 4
        for q in data:
            for field in ["quarter", "total_orders", "total_revenue", "delivered_orders",
                          "avg_order_value", "fulfillment_rate"]:
                assert field in q
            assert isinstance(q["total_orders"], int)
            assert isinstance(q["total_revenue"], (int, float))

    def test_quarters_sorted_and_labelled(self, client):
        """Test that quarters are labelled Qn-YYYY and returned in order."""
        data = client.get("/api/reports/quarterly").json()
        assert [q["quarter"] for q in data] == ["Q1-2025", "Q2-2025", "Q3-2025", "Q4-2025"]

    def test_quarterly_totals_match_orders(self, client):
        """Test that quarterly counts and revenue add up to the orders endpoint."""
        all_orders = orders_for(client)
        data = client.get("/api/reports/quarterly").json()

        assert sum(q["total_orders"] for q in data) == len(all_orders)
        total = sum(o["total_value"] for o in all_orders)
        assert abs(sum(q["total_revenue"] for q in data) - total) < 0.05

    def test_quarterly_calculations(self, client):
        """Test average order value and fulfillment rate for each quarter."""
        for q in client.get("/api/reports/quarterly").json():
            assert abs(q["avg_order_value"] - q["total_revenue"] / q["total_orders"]) < 0.01
            expected_rate = q["delivered_orders"] / q["total_orders"] * 100
            assert abs(q["fulfillment_rate"] - expected_rate) < 0.05

    def test_quarterly_revenue_rounded_to_cents(self, client):
        """Test that money values carry at most two decimals (no float noise)."""
        for q in client.get("/api/reports/quarterly").json():
            assert q["total_revenue"] == round(q["total_revenue"], 2)
            assert q["avg_order_value"] == round(q["avg_order_value"], 2)

    @pytest.mark.parametrize("query", [
        "?warehouse=Tokyo",
        "?category=Sensors",
        "?status=Delivered",
        "?month=2025-03",
        "?month=Q2-2025",
        "?warehouse=London&category=Circuit Boards&status=Shipped",
    ])
    def test_quarterly_respects_filters(self, client, query):
        """Test that each global filter narrows the report to the same orders as /api/orders."""
        expected = orders_for(client, query)
        data = client.get(f"/api/reports/quarterly{query}").json()
        assert sum(q["total_orders"] for q in data) == len(expected)
        assert abs(sum(q["total_revenue"] for q in data) - sum(o["total_value"] for o in expected)) < 0.05

    def test_quarterly_month_filter_limits_quarters(self, client):
        """Test that a single-month filter returns only that month's quarter."""
        data = client.get("/api/reports/quarterly?month=2025-05").json()
        assert [q["quarter"] for q in data] == ["Q2-2025"]

    def test_quarterly_all_values_ignored(self, client):
        """Test that 'all' filter values behave like no filter."""
        unfiltered = client.get("/api/reports/quarterly").json()
        explicit_all = client.get(
            "/api/reports/quarterly?warehouse=all&category=all&status=all&month=all"
        ).json()
        assert explicit_all == unfiltered

    def test_quarterly_no_matches_returns_empty_list(self, client):
        """Test that a filter matching nothing returns an empty list, not an error."""
        response = client.get("/api/reports/quarterly?warehouse=Nowhere")
        assert response.status_code == 200
        assert response.json() == []


class TestMonthlyTrends:
    """Test suite for GET /api/reports/monthly-trends."""

    def test_get_monthly_trends(self, client):
        """Test the monthly trend structure, order and coverage."""
        response = client.get("/api/reports/monthly-trends")
        assert response.status_code == 200

        data = response.json()
        months = [m["month"] for m in data]
        assert months == sorted(months)
        assert len(months) == 12
        for m in data:
            for field in ["month", "order_count", "revenue", "delivered_count"]:
                assert field in m
            assert len(m["month"]) == 7 and m["month"][4] == "-"

    def test_monthly_revenue_rounded_to_cents(self, client):
        """Test that monthly revenue carries at most two decimals."""
        for m in client.get("/api/reports/monthly-trends").json():
            assert m["revenue"] == round(m["revenue"], 2)

    @pytest.mark.parametrize("query", [
        "?warehouse=San Francisco",
        "?category=Power Supplies",
        "?status=Processing",
        "?month=Q4-2025",
    ])
    def test_monthly_respects_filters(self, client, query):
        """Test that each global filter narrows the trend to the same orders as /api/orders."""
        expected = orders_for(client, query)
        data = client.get(f"/api/reports/monthly-trends{query}").json()
        assert sum(m["order_count"] for m in data) == len(expected)
        assert abs(sum(m["revenue"] for m in data) - sum(o["total_value"] for o in expected)) < 0.05

    def test_monthly_single_month_filter(self, client):
        """Test that a month filter returns just that month."""
        data = client.get("/api/reports/monthly-trends?month=2025-07").json()
        assert [m["month"] for m in data] == ["2025-07"]

    def test_monthly_matches_quarterly_totals(self, client):
        """Test that monthly and quarterly reports agree on totals."""
        monthly = client.get("/api/reports/monthly-trends?warehouse=Tokyo").json()
        quarterly = client.get("/api/reports/quarterly?warehouse=Tokyo").json()
        assert sum(m["order_count"] for m in monthly) == sum(q["total_orders"] for q in quarterly)
        assert abs(sum(m["revenue"] for m in monthly) - sum(q["total_revenue"] for q in quarterly)) < 0.05
