import pytest

from app.app import ServiceHubEngine, render_html_dashboard
from app.db import seed_demo_data
from app.integration import export_tickets_csv, sign_payload, validate_transition, verify_signature


@pytest.fixture
def engine(tmp_path):
    db_file = tmp_path / "test_hub.db"
    seed_demo_data(db_file)
    return ServiceHubEngine(db_file)


def test_seed_and_summary(engine):
    summary = engine.get_dashboard_summary()
    assert summary["total_tickets"] == 5
    assert summary["equipment_models"] == 6
    assert summary["estimated_revenue_rub"] == 28200.0


def test_create_ticket_dispatches_webhooks(engine):
    res = engine.create_ticket(
        client_id=1,
        equipment_id=2,
        issue_type="repair",
        description="Не поднимается туннель WireGuard на резервном маршрутизаторе",
        priority="high",
        estimated_cost=3500.0,
    )
    assert res["ticket_number"] == "JSM-2026-0006"
    assert res["status"] == "new"
    assert len(res["deliveries"]) == 3
    logs = engine.list_webhook_logs()
    assert len(logs) == 3
    assert all(l["delivery_status"] == "delivered" for l in logs)


def test_valid_status_transition(engine):
    res = engine.update_ticket_status(3, "in_progress", comment="Инженер выехал на объект")
    assert res["old_status"] == "new"
    assert res["new_status"] == "in_progress"
    assert len(res["deliveries"]) == 3


def test_invalid_status_transition_raises(engine):
    with pytest.raises(ValueError, match="Недопустимый переход"):
        engine.update_ticket_status(5, "in_progress")


def test_validation_rejects_short_description(engine):
    with pytest.raises(ValueError, match="минимум 5 символов"):
        engine.create_ticket(1, 1, "repair", "ой")


def test_hmac_signature_roundtrip():
    payload = b'{"ticket_id": 1, "status": "new"}'
    sig = sign_payload("jsm_secret", payload)
    assert verify_signature("jsm_secret", payload, sig) is True
    assert verify_signature("wrong_secret", payload, sig) is False


def test_export_csv_contains_headers_and_rows(engine):
    csv_text = export_tickets_csv(engine.db_path)
    assert "Номер заявки;Клиент;Организация" in csv_text
    assert "JSM-2026-0001" in csv_text
    assert "POS-терминал АТОЛ Optima 11" in csv_text


def test_html_dashboard_renders(engine):
    html = render_html_dashboard(engine)
    assert "ООО «Жасмин»" in html
    assert "JSM-2026-0001" in html
    assert validate_transition("in_progress", "resolved") is True
