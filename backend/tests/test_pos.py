from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.database import TenantSession
from app.main import app
from tests.test_commerce import create_package, development_headers


def create_product(
    client: TestClient, name: str, price_cents: int, *, taxable: bool = True
) -> dict[str, object]:
    response = client.post(
        "/api/v1/product-offers",
        headers=development_headers(),
        json={"name": name, "category": "retail", "price_cents": price_cents, "taxable": taxable},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_cart_sale_with_discount_tax_and_receipt(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        water = create_product(client, "Electrolyte water", 400)
        package = create_package(client)
        tax = client.patch(
            "/api/v1/locations/loc_a/sales-tax",
            headers=development_headers(),
            json={"sales_tax_rate_bps": 650},
        )
        assert tax.status_code == 200
        assert tax.json()["sales_tax_rate_bps"] == 650
        catalog = client.get("/api/v1/commerce/catalog", headers=development_headers("front_desk"))
        assert [item["name"] for item in catalog.json()["product_offers"]] == ["Electrolyte water"]

        body = {
            "location_id": "loc_a",
            "items": [
                {"item_type": "product", "item_id": water["id"], "quantity": 3},
                {"item_type": "package", "item_id": package["id"]},
            ],
            "discount_cents": 3020,
            "discount_reason": "Loyalty 10%",
            "idempotency_key": "sale-1",
        }
        sale = client.post(
            "/api/v1/clients/client_a/sales", headers=development_headers(), json=body
        )
        assert sale.status_code == 201, sale.text
        invoice = sale.json()
        # 1200 taxable of 31100 subtotal; the 3020 discount is shared proportionally.
        assert invoice["subtotal_cents"] == 31100
        assert invoice["discount_cents"] == 3020
        assert invoice["tax_cents"] == 70
        assert invoice["total_cents"] == 31100 - 3020 + 70
        assert {line["item_type"] for line in invoice["lines"]} == {"product", "package"}
        retry = client.post(
            "/api/v1/clients/client_a/sales", headers=development_headers(), json=body
        )
        assert retry.json()["id"] == invoice["id"]

        early = client.post(
            f"/api/v1/invoices/{invoice['id']}/receipt", headers=development_headers()
        )
        assert early.status_code == 409
        paid = client.post(
            f"/api/v1/invoices/{invoice['id']}/payments",
            headers=development_headers(),
            json={"provider": "cash", "idempotency_key": "sale-1:payment"},
        )
        assert paid.status_code == 201, paid.text
        assert paid.json()["status"] == "paid"
        commerce = client.get(
            "/api/v1/clients/client_a/commerce", headers=development_headers()
        ).json()
        assert commerce["balances"] == [{"modality_id": None, "balance": 5}]

        receipt = client.post(
            f"/api/v1/invoices/{invoice['id']}/receipt", headers=development_headers()
        )
        assert receipt.status_code == 200, receipt.text
        assert receipt.json()["status"] in {"queued", "canceled"}


def test_sale_rules_and_permissions(seeded_factory: sessionmaker[TenantSession]) -> None:
    with TestClient(app) as client:
        water = create_product(client, "Water", 300, taxable=False)
        package = create_package(client)

        def sell(items: list[dict[str, object]], key: str, **extra: object) -> int:
            return client.post(
                "/api/v1/clients/client_a/sales",
                headers=development_headers(),
                json={"location_id": "loc_a", "items": items, "idempotency_key": key, **extra},
            ).status_code

        product = {"item_type": "product", "item_id": water["id"]}
        assert sell([{"item_type": "package", "item_id": package["id"], "quantity": 2}], "a") == 400
        assert sell([product], "b", discount_cents=100) == 400
        assert sell([product], "c", discount_cents=400, discount_reason="x") == 400
        assert sell([product], "d", discount_cents=300, discount_reason="free") == 400
        assert sell([{"item_type": "product", "item_id": "missing"}], "e") == 404
        assert sell([product], "f") == 201

        front_desk_create = client.post(
            "/api/v1/product-offers",
            headers=development_headers("front_desk"),
            json={"name": "Towel", "category": "retail", "price_cents": 100},
        )
        assert front_desk_create.status_code == 403
        retired = client.patch(
            f"/api/v1/product-offers/{water['id']}",
            headers=development_headers(),
            json={"active": False},
        )
        assert retired.json()["active"] is False
        assert sell([product], "g") == 409
        other_tenant = client.get(
            "/api/v1/commerce/catalog", headers=development_headers(organization_id="org_b")
        )
        assert other_tenant.json()["product_offers"] == []


def test_sale_retries_duplicates_and_legacy_products(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        package = create_package(client)
        water = create_product(client, "Water", 300)

        def sell(items: list[dict[str, object]], key: str) -> int:
            return client.post(
                "/api/v1/clients/client_a/sales",
                headers=development_headers(),
                json={"location_id": "loc_a", "items": items, "idempotency_key": key},
            ).status_code

        product_line = {"item_type": "product", "item_id": water["id"], "quantity": 2}
        assert sell([product_line], "retry") == 201
        assert sell([product_line], "retry") == 201
        assert sell([{**product_line, "quantity": 3}], "retry") == 409
        package_line = {"item_type": "package", "item_id": package["id"]}
        assert sell([package_line, package_line], "duplicate") == 422
        legacy = client.post(
            "/api/v1/clients/client_a/invoices",
            headers=development_headers(),
            json={
                "location_id": "loc_a",
                "item_type": "product",
                "item_id": water["id"],
                "idempotency_key": "legacy-product",
            },
        )
        assert legacy.status_code == 422, legacy.text
