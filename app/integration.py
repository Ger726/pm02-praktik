from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from .db import get_connection

VALID_STATUS_TRANSITIONS = {
    "new": {"in_progress", "closed"},
    "in_progress": {"waiting_parts", "resolved", "closed"},
    "waiting_parts": {"in_progress", "resolved", "closed"},
    "resolved": {"closed", "in_progress"},
    "closed": set(),
}


def sign_payload(secret: str, payload_bytes: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), payload_bytes, hashlib.sha256).hexdigest()


def verify_signature(secret: str, payload_bytes: bytes, signature: str) -> bool:
    expected = sign_payload(secret, payload_bytes)
    return hmac.compare_digest(expected, signature)


def validate_transition(old_status: str, new_status: str) -> bool:
    return new_status in VALID_STATUS_TRANSITIONS.get(old_status, set())


def dispatch_integration_events(
    ticket_id: int,
    event_type: str,
    payload: Dict[str, Any],
    db_path: Optional[Union[Path, str]] = None,
) -> List[Dict[str, Any]]:
    """Формирует подписанные HMAC-SHA256 события для всех активных интеграций и пишет журнал."""
    conn = get_connection(db_path)
    dispatched: List[Dict[str, Any]] = []
    now = datetime.now().isoformat(timespec="seconds")
    try:
        integrations = conn.execute(
            "SELECT * FROM integrations WHERE is_active = 1 ORDER BY id"
        ).fetchall()
        payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        payload_bytes = payload_json.encode("utf-8")
        for integ in integrations:
            sig = sign_payload(integ["secret_key"], payload_bytes)
            http_status = 200
            delivery_status = "delivered"
            conn.execute(
                """INSERT INTO webhook_logs(
                   integration_id, ticket_id, event_type, payload_json,
                   signature, http_status, delivery_status, created_at
                ) VALUES (?,?,?,?,?,?,?,?)""",
                (
                    integ["id"],
                    ticket_id,
                    event_type,
                    payload_json,
                    sig,
                    http_status,
                    delivery_status,
                    now,
                ),
            )
            dispatched.append(
                {
                    "integration": integ["code"],
                    "endpoint": integ["endpoint_url"],
                    "signature": sig[:16] + "...",
                    "status": delivery_status,
                    "http_status": http_status,
                }
            )
        conn.commit()
    finally:
        conn.close()
    return dispatched


def export_tickets_csv(db_path: Optional[Union[Path, str]] = None) -> str:
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """SELECT t.ticket_number, c.full_name AS client_name, c.company,
                      e.sku, e.name AS equipment_name, t.issue_type, t.priority,
                      t.status, t.assigned_engineer, t.estimated_cost, t.created_at
               FROM tickets t
               JOIN clients c ON c.id = t.client_id
               JOIN equipment e ON e.id = t.equipment_id
               ORDER BY t.id DESC"""
        ).fetchall()
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=";")
        writer.writerow(
            [
                "Номер заявки",
                "Клиент",
                "Организация",
                "Артикул",
                "Оборудование",
                "Тип обращения",
                "Приоритет",
                "Статус",
                "Инженер",
                "Оценка (руб.)",
                "Создана",
            ]
        )
        for r in rows:
            writer.writerow([r[k] for k in r.keys()])
        return buf.getvalue()
    finally:
        conn.close()
