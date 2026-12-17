from __future__ import annotations

import json
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Union
from urllib.parse import urlparse

from .db import get_connection, init_db, seed_demo_data
from .integration import dispatch_integration_events, export_tickets_csv, validate_transition


class ServiceHubEngine:
    """Ядро интеграционной платформы «Жасмин Сервис-Хаб» (ООО «Жасмин»)."""

    def __init__(self, db_path: Optional[Union[Path, str]] = None):
        self.db_path = db_path
        init_db(self.db_path)

    def get_dashboard_summary(self) -> Dict[str, Any]:
        conn = get_connection(self.db_path)
        try:
            total = conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0]
            by_status = {
                r["status"]: r["cnt"]
                for r in conn.execute("SELECT status, COUNT(*) AS cnt FROM tickets GROUP BY status")
            }
            revenue = conn.execute("SELECT COALESCE(SUM(estimated_cost), 0) FROM tickets").fetchone()[0]
            webhooks = conn.execute("SELECT COUNT(*) FROM webhook_logs").fetchone()[0]
            equipment_cnt = conn.execute("SELECT COUNT(*) FROM equipment").fetchone()[0]
            return {
                "total_tickets": total,
                "by_status": by_status,
                "estimated_revenue_rub": round(float(revenue), 2),
                "webhook_deliveries": webhooks,
                "equipment_models": equipment_cnt,
            }
        finally:
            conn.close()

    def list_tickets(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        conn = get_connection(self.db_path)
        try:
            sql = """SELECT t.*, c.full_name AS client_name, c.company, e.sku, e.name AS equipment_name
                     FROM tickets t
                     JOIN clients c ON c.id = t.client_id
                     JOIN equipment e ON e.id = t.equipment_id"""
            params: List[Any] = []
            if status:
                sql += " WHERE t.status = ?"
                params.append(status)
            sql += " ORDER BY t.id DESC"
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def create_ticket(
        self,
        client_id: int,
        equipment_id: int,
        issue_type: str,
        description: str,
        priority: str = "normal",
        assigned_engineer: str = "Веселков Р.А.",
        estimated_cost: float = 0.0,
    ) -> Dict[str, Any]:
        if not description or len(description.strip()) < 5:
            raise ValueError("Описание неисправности должно содержать минимум 5 символов")
        if estimated_cost < 0:
            raise ValueError("Оценочная стоимость не может быть отрицательной")
        conn = get_connection(self.db_path)
        now = datetime.now().isoformat(timespec="seconds")
        try:
            seq = conn.execute("SELECT COUNT(*) + 1 FROM tickets").fetchone()[0]
            ticket_number = f"JSM-2026-{seq:04d}"
            cur = conn.execute(
                """INSERT INTO tickets(ticket_number, client_id, equipment_id, issue_type,
                   priority, status, description, assigned_engineer, estimated_cost, created_at, updated_at)
                   VALUES (?,?,?,?,?,'new',?,?,?,?,?)""",
                (
                    ticket_number,
                    client_id,
                    equipment_id,
                    issue_type,
                    priority,
                    description.strip(),
                    assigned_engineer,
                    float(estimated_cost),
                    now,
                    now,
                ),
            )
            ticket_id = int(cur.lastrowid)
            conn.execute(
                """INSERT INTO ticket_history(ticket_id, old_status, new_status, comment, changed_by, changed_at)
                   VALUES (?,?,?,?,?,?)""",
                (ticket_id, None, "new", "Заявка создана через API", assigned_engineer, now),
            )
            conn.commit()
        finally:
            conn.close()

        deliveries = dispatch_integration_events(
            ticket_id=ticket_id,
            event_type="ticket.created",
            payload={
                "ticket_id": ticket_id,
                "ticket_number": ticket_number,
                "priority": priority,
                "status": "new",
            },
            db_path=self.db_path,
        )
        return {
            "id": ticket_id,
            "ticket_number": ticket_number,
            "status": "new",
            "deliveries": deliveries,
        }

    def update_ticket_status(
        self,
        ticket_id: int,
        new_status: str,
        comment: str = "",
        changed_by: str = "Веселков Р.А.",
    ) -> Dict[str, Any]:
        conn = get_connection(self.db_path)
        now = datetime.now().isoformat(timespec="seconds")
        try:
            row = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
            if not row:
                raise KeyError(f"Заявка #{ticket_id} не найдена")
            old_status = row["status"]
            if not validate_transition(old_status, new_status):
                raise ValueError(f"Недопустимый переход статуса: {old_status} -> {new_status}")
            conn.execute(
                "UPDATE tickets SET status = ?, updated_at = ? WHERE id = ?",
                (new_status, now, ticket_id),
            )
            conn.execute(
                """INSERT INTO ticket_history(ticket_id, old_status, new_status, comment, changed_by, changed_at)
                   VALUES (?,?,?,?,?,?)""",
                (ticket_id, old_status, new_status, comment or "Смена статуса", changed_by, now),
            )
            conn.commit()
            ticket_number = row["ticket_number"]
        finally:
            conn.close()

        deliveries = dispatch_integration_events(
            ticket_id=ticket_id,
            event_type="ticket.status_changed",
            payload={
                "ticket_id": ticket_id,
                "ticket_number": ticket_number,
                "old_status": old_status,
                "new_status": new_status,
            },
            db_path=self.db_path,
        )
        return {
            "id": ticket_id,
            "ticket_number": ticket_number,
            "old_status": old_status,
            "new_status": new_status,
            "deliveries": deliveries,
        }

    def list_webhook_logs(self, limit: int = 20) -> List[Dict[str, Any]]:
        conn = get_connection(self.db_path)
        try:
            rows = conn.execute(
                """SELECT w.id, i.code AS integration_code, i.name AS integration_name,
                          w.ticket_id, w.event_type, w.http_status, w.delivery_status,
                          substr(w.signature, 1, 16) AS signature_short, w.created_at
                   FROM webhook_logs w
                   JOIN integrations i ON i.id = w.integration_id
                   ORDER BY w.id DESC LIMIT ?""",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


STATUS_LABELS = {
    "new": ("Новая", "st-new"),
    "in_progress": ("В работе", "st-prog"),
    "waiting_parts": ("Ожидает ЗИП", "st-wait"),
    "resolved": ("Выполнена", "st-res"),
    "closed": ("Закрыта", "st-cls"),
}

PRIORITY_LABELS = {
    "critical": ("Критический", "pr-crit"),
    "high": ("Высокий", "pr-high"),
    "normal": ("Обычный", "pr-norm"),
    "low": ("Низкий", "pr-low"),
}


def render_html_dashboard(engine: ServiceHubEngine) -> str:
    """Рендерит оперативную консоль диспетчера ООО «Жасмин» в промышленном стиле."""
    summary = engine.get_dashboard_summary()
    tickets = engine.list_tickets()
    logs = engine.list_webhook_logs(6)

    rows_html = []
    for t in tickets:
        st_lbl, st_cls = STATUS_LABELS.get(t["status"], (t["status"], "st-cls"))
        pr_lbl, pr_cls = PRIORITY_LABELS.get(t["priority"], (t["priority"], "pr-norm"))
        cost_str = f"{t['estimated_cost']:,.0f} ₽".replace(",", " ")
        rows_html.append(
            f"<tr>"
            f"<td class='mono id-col'>{t['ticket_number']}</td>"
            f"<td><div class='cell-main'>{t['client_name']}</div><div class='cell-sub'>{t['company'] or ''}</div></td>"
            f"<td><div class='cell-main'>{t['equipment_name']}</div><div class='cell-sub mono'>{t['sku']}</div></td>"
            f"<td><span class='prio {pr_cls}'>{pr_lbl}</span></td>"
            f"<td><span class='tag {st_cls}'>{st_lbl}</span></td>"
            f"<td class='mono cost-col'>{cost_str}</td>"
            f"</tr>"
        )
    rows_str = "".join(rows_html)

    logs_html = []
    for l in logs:
        logs_html.append(
            f"<tr>"
            f"<td class='mono'>#{l['id']}</td>"
            f"<td class='mono gw-col'>{l['integration_code']}</td>"
            f"<td class='mono'>{l['event_type']}</td>"
            f"<td><span class='http-ok'>HTTP {l['http_status']}</span></td>"
            f"<td class='mono sig-col'>{l['signature_short']}…</td>"
            f"<td><span class='tag st-res'>{l['delivery_status']}</span></td>"
            f"</tr>"
        )
    logs_str = "".join(logs_html) or (
        "<tr><td colspan='6' class='empty-row'>Исходящие события появятся после создания или обновления заявки</td></tr>"
    )

    rev_str = f"{summary['estimated_revenue_rub']:,.0f} ₽".replace(",", " ")
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<title>Жасмин Сервис-Хаб — Консоль диспетчера (ООО «Жасмин»)</title>
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    font-family: "DejaVu Sans", "Liberation Sans", Arial, sans-serif;
    background: #F3F1EC;
    color: #1F262A;
    font-size: 12px;
    line-height: 1.4;
  }}
  .shell {{ display: table; width: 100%; min-height: 100vh; table-layout: fixed; }}
  .sidebar {{
    display: table-cell;
    width: 215px;
    vertical-align: top;
    background: #1C242B;
    color: #D8DFE5;
    padding: 20px 16px;
    border-right: 3px solid #C85A32;
  }}
  .brand {{ padding-bottom: 16px; border-bottom: 1px solid #303C47; margin-bottom: 18px; }}
  .brand-code {{ font-family: "DejaVu Sans Mono", monospace; font-size: 11px; color: #E28765; letter-spacing: 1.2px; }}
  .brand-title {{ font-size: 16px; font-weight: 700; color: #FFFFFF; margin-top: 4px; }}
  .brand-org {{ font-size: 10.5px; color: #8FA0AE; margin-top: 2px; }}
  .nav-group {{ margin-bottom: 18px; }}
  .nav-label {{ font-size: 9.5px; text-transform: uppercase; letter-spacing: 1px; color: #7C8D9B; margin-bottom: 8px; }}
  .nav-item {{
    display: block;
    padding: 7px 10px;
    margin-bottom: 4px;
    border-radius: 3px;
    color: #C7D1DA;
    font-size: 11.5px;
  }}
  .nav-item.active {{ background: #2A3540; color: #FFFFFF; font-weight: 700; border-left: 3px solid #C85A32; }}
  .gw-box {{
    margin-top: 20px;
    padding: 10px;
    background: #232D36;
    border: 1px solid #34424E;
    border-radius: 3px;
  }}
  .gw-row {{ font-size: 10.5px; margin-top: 6px; color: #B8C5D0; }}
  .dot-ok {{ display: inline-block; width: 7px; height: 7px; border-radius: 50%; background: #2FA38A; margin-right: 6px; }}
  .main {{ display: table-cell; vertical-align: top; padding: 20px 24px; }}
  .topbar {{
    display: table;
    width: 100%;
    padding-bottom: 12px;
    margin-bottom: 16px;
    border-bottom: 1px solid #D6D1C7;
  }}
  .topbar-left {{ display: table-cell; vertical-align: middle; }}
  .topbar-right {{ display: table-cell; vertical-align: middle; text-align: right; }}
  h1 {{ font-size: 18px; font-weight: 700; color: #1C242B; }}
  .subtitle {{ font-size: 11px; color: #5C6770; margin-top: 2px; }}
  .btn {{
    display: inline-block;
    padding: 6px 12px;
    font-size: 11px;
    font-weight: 700;
    border-radius: 3px;
    margin-left: 6px;
  }}
  .btn-primary {{ background: #C85A32; color: #FFFFFF; }}
  .btn-outline {{ background: #FFFFFF; color: #1C242B; border: 1px solid #B8B2A6; }}
  .kpi-row {{ display: table; width: 100%; border-spacing: 10px 0; margin: 0 -10px 16px -10px; }}
  .kpi-card {{
    display: table-cell;
    width: 25%;
    background: #FFFFFF;
    border: 1px solid #D6D1C7;
    border-left: 4px solid #1F6E6C;
    border-radius: 3px;
    padding: 10px 12px;
  }}
  .kpi-card.accent-copper {{ border-left-color: #C85A32; }}
  .kpi-card.accent-slate {{ border-left-color: #3D5368; }}
  .kpi-title {{ font-size: 10px; text-transform: uppercase; letter-spacing: 0.6px; color: #636E75; }}
  .kpi-val {{ font-size: 20px; font-weight: 700; color: #1C242B; margin-top: 4px; }}
  .panel {{
    background: #FFFFFF;
    border: 1px solid #D6D1C7;
    border-radius: 3px;
    margin-bottom: 16px;
    overflow: hidden;
  }}
  .panel-head {{
    background: #EAE6DE;
    padding: 8px 14px;
    border-bottom: 1px solid #D6D1C7;
    font-size: 12px;
    font-weight: 700;
    color: #1C242B;
  }}
  .panel-head span {{ font-weight: 400; color: #5C6770; font-size: 10.5px; margin-left: 8px; }}
  table.data {{ width: 100%; border-collapse: collapse; }}
  table.data th {{
    background: #FAF8F5;
    color: #4B555E;
    font-size: 10px;
    text-transform: uppercase;
    letter-spacing: 0.5px;
    text-align: left;
    padding: 8px 12px;
    border-bottom: 1px solid #D6D1C7;
  }}
  table.data td {{
    padding: 7px 12px;
    border-bottom: 1px solid #ECE8E0;
    vertical-align: middle;
    font-size: 11px;
  }}
  .mono {{ font-family: "DejaVu Sans Mono", monospace; font-size: 10.5px; }}
  .id-col {{ font-weight: 700; color: #1F6E6C; white-space: nowrap; }}
  .cost-col {{ font-weight: 700; text-align: right; white-space: nowrap; }}
  .cell-main {{ font-weight: 700; color: #1F262A; }}
  .cell-sub {{ font-size: 10px; color: #6C7780; }}
  .tag {{
    display: inline-block;
    padding: 2px 7px;
    border-radius: 2px;
    font-size: 10px;
    font-weight: 700;
    white-space: nowrap;
  }}
  .st-new {{ background: #E3F0EF; color: #155B59; border: 1px solid #A8D2CE; }}
  .st-prog {{ background: #FCECE4; color: #9E3E1C; border: 1px solid #EABAA5; }}
  .st-wait {{ background: #FBF4DC; color: #8A6208; border: 1px solid #E5CE80; }}
  .st-res {{ background: #E4F3E8; color: #1F6B36; border: 1px solid #A6D7B4; }}
  .st-cls {{ background: #E9ECEF; color: #4A545C; border: 1px solid #C8CFD5; }}
  .prio {{ font-size: 10.5px; font-weight: 700; }}
  .pr-crit {{ color: #B42318; }}
  .pr-high {{ color: #C85A32; }}
  .pr-norm {{ color: #1F6E6C; }}
  .pr-low {{ color: #6C7780; }}
  .http-ok {{ font-family: "DejaVu Sans Mono", monospace; font-size: 10px; color: #1F6B36; font-weight: 700; }}
  .gw-col {{ color: #1C242B; font-weight: 700; }}
  .sig-col {{ color: #5C6770; }}
  .empty-row {{ text-align: center; color: #6C7780; padding: 14px; }}
</style>
</head>
<body>
<div class="shell">
  <aside class="sidebar">
    <div class="brand">
      <div class="brand-code">JSM-HUB // ПМ.02</div>
      <div class="brand-title">Жасмин Сервис-Хаб</div>
      <div class="brand-org">ООО «Жасмин» · г. Дудинка</div>
    </div>
    <div class="nav-group">
      <div class="nav-label">Оперативный контур</div>
      <div class="nav-item active">Диспетчерская панель</div>
      <div class="nav-item">Реестр заявок</div>
      <div class="nav-item">Каталог оборудования</div>
      <div class="nav-item">История переходов</div>
    </div>
    <div class="nav-group">
      <div class="nav-label">Интеграции</div>
      <div class="nav-item">Шлюзы HMAC-SHA256</div>
      <div class="nav-item">Выгрузка CSV / 1С</div>
    </div>
    <div class="gw-box">
      <div class="nav-label">Активные шлюзы</div>
      <div class="gw-row"><span class="dot-ok"></span>Telegram-шлюз</div>
      <div class="gw-row"><span class="dot-ok"></span>1С:Предприятие</div>
      <div class="gw-row"><span class="dot-ok"></span>CRM-коннектор</div>
    </div>
  </aside>
  <main class="main">
    <div class="topbar">
      <div class="topbar-left">
        <h1>Оперативная панель диспетчера</h1>
        <div class="subtitle">Подразделение: Обслуживание оборудования и IT-инфраструктуры · HTTP 127.0.0.1:8052</div>
      </div>
      <div class="topbar-right">
        <span class="btn btn-outline">Экспорт CSV</span>
        <span class="btn btn-primary">+ Новая заявка</span>
      </div>
    </div>
    <div class="kpi-row">
      <div class="kpi-card">
        <div class="kpi-title">Всего заявок</div>
        <div class="kpi-val">{summary['total_tickets']}</div>
      </div>
      <div class="kpi-card accent-copper">
        <div class="kpi-title">Оценка работ</div>
        <div class="kpi-val">{rev_str}</div>
      </div>
      <div class="kpi-card accent-slate">
        <div class="kpi-title">Моделей в каталоге</div>
        <div class="kpi-val">{summary['equipment_models']}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-title">Доставлено вебхуков</div>
        <div class="kpi-val">{summary['webhook_deliveries']}</div>
      </div>
    </div>
    <div class="panel">
      <div class="panel-head">Реестр сервисных заявок <span>service_hub.db · 3НФ</span></div>
      <table class="data">
        <thead>
          <tr><th>Номер</th><th>Клиент / Организация</th><th>Оборудование / SKU</th><th>Приоритет</th><th>Статус</th><th style="text-align:right">Оценка</th></tr>
        </thead>
        <tbody>{rows_str}</tbody>
      </table>
    </div>
    <div class="panel">
      <div class="panel-head">Журнал исходящих вебхуков <span>криптографическая подпись HMAC-SHA256</span></div>
      <table class="data">
        <thead>
          <tr><th>ID</th><th>Шлюз</th><th>Событие</th><th>Ответ</th><th>Подпись (SHA-256)</th><th>Статус</th></tr>
        </thead>
        <tbody>{logs_str}</tbody>
      </table>
    </div>
  </main>
</div>
</body>
</html>"""


def create_server(
    host: str = "127.0.0.1",
    port: int = 8052,
    db_path: Optional[Union[Path, str]] = None,
) -> HTTPServer:
    engine = ServiceHubEngine(db_path)

    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, data: Any) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/":
                html = render_html_dashboard(engine).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(html)
            elif path == "/api/health":
                self._send_json(200, {"status": "ok", "service": "jasmin-service-hub"})
            elif path == "/api/summary":
                self._send_json(200, engine.get_dashboard_summary())
            elif path == "/api/tickets":
                self._send_json(200, engine.list_tickets())
            elif path == "/api/webhooks":
                self._send_json(200, engine.list_webhook_logs())
            elif path == "/api/export/csv":
                csv_data = export_tickets_csv(db_path).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.end_headers()
                self.wfile.write(csv_data)
            else:
                self._send_json(404, {"error": "Not found"})

        def log_message(self, format: str, *args: Any) -> None:
            return

    return HTTPServer((host, port), Handler)


if __name__ == "__main__":
    seed_demo_data()
    srv = create_server()
    print("Jasmin Service-Hub running on http://127.0.0.1:8052")
    srv.serve_forever()
