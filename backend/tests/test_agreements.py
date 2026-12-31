from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.database import TenantSession
from app.main import app
from tests.test_commerce import create_package, development_headers
from tests.test_pos import create_product


def test_memberships_and_packages_need_a_signed_agreement(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        package = create_package(client)
        water = create_product(client, "Water", 300)
        template = client.post(
            "/api/v1/form-templates",
            headers=development_headers(),
            json={
                "name": "Membership & package agreement",
                "kind": "purchase_agreement",
                "body": "Memberships renew monthly until canceled with 30 days notice.",
                "requires_signature": True,
            },
        )
        assert template.status_code == 201, template.text
        with_questions = client.post(
            "/api/v1/form-templates",
            headers=development_headers(),
            json={
                "name": "Agreement with questions",
                "kind": "purchase_agreement",
                "questions": [{"key": "ok", "label": "I agree", "type": "boolean"}],
            },
        )
        assert with_questions.status_code == 422, with_questions.text

        def sell(item_type: str, item_id: str, key: str) -> int:
            return client.post(
                "/api/v1/clients/client_a/sales",
                headers=development_headers(),
                json={
                    "location_id": "loc_a",
                    "items": [{"item_type": item_type, "item_id": item_id}],
                    "idempotency_key": key,
                },
            ).status_code

        assert sell("package", str(package["id"]), "unsigned") == 409
        assert sell("product", str(water["id"]), "product-only") == 201
        signed = client.post(
            "/api/v1/clients/client_a/form-submissions",
            headers=development_headers(),
            json={"template_id": template.json()["id"], "signed_name": "Avery Client"},
        )
        assert signed.status_code == 201, signed.text
        assert sell("package", str(package["id"]), "signed") == 201
