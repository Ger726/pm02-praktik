from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Optional, Union

DB_PATH = Path(__file__).resolve().parent / "service_hub.db"

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS equipment (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    warranty_months INTEGER NOT NULL CHECK(warranty_months >= 0),
    price_rub REAL NOT NULL CHECK(price_rub >= 0),
    in_stock INTEGER NOT NULL DEFAULT 0 CHECK(in_stock >= 0)
);

CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name TEXT NOT NULL,
    company TEXT,
    phone TEXT NOT NULL,
    email TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_number TEXT NOT NULL UNIQUE,
    client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE RESTRICT,
    equipment_id INTEGER NOT NULL REFERENCES equipment(id) ON DELETE RESTRICT,
    issue_type TEXT NOT NULL CHECK(issue_type IN ('repair', 'maintenance', 'installation', 'consultation')),
    priority TEXT NOT NULL DEFAULT 'normal' CHECK(priority IN ('low', 'normal', 'high', 'critical')),
    status TEXT NOT NULL DEFAULT 'new' CHECK(status IN ('new', 'in_progress', 'waiting_parts', 'resolved', 'closed')),
    description TEXT NOT NULL,
    assigned_engineer TEXT,
    estimated_cost REAL DEFAULT 0 CHECK(estimated_cost >= 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ticket_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    old_status TEXT,
    new_status TEXT NOT NULL,
    comment TEXT,
    changed_by TEXT NOT NULL,
    changed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS integrations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    endpoint_url TEXT NOT NULL,
    secret_key TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    retry_limit INTEGER NOT NULL DEFAULT 3
);

CREATE TABLE IF NOT EXISTS webhook_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    integration_id INTEGER NOT NULL REFERENCES integrations(id) ON DELETE CASCADE,
    ticket_id INTEGER REFERENCES tickets(id) ON DELETE SET NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    signature TEXT NOT NULL,
    http_status INTEGER NOT NULL,
    delivery_status TEXT NOT NULL CHECK(delivery_status IN ('delivered', 'failed', 'queued')),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets(status);
CREATE INDEX IF NOT EXISTS idx_tickets_client ON tickets(client_id);
CREATE INDEX IF NOT EXISTS idx_tickets_equipment ON tickets(equipment_id);
CREATE INDEX IF NOT EXISTS idx_history_ticket ON ticket_history(ticket_id);
CREATE INDEX IF NOT EXISTS idx_webhook_logs_ticket ON webhook_logs(ticket_id);
"""


def get_connection(db_path: Optional[Union[Path, str]] = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path else DB_PATH
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(db_path: Optional[Union[Path, str]] = None) -> None:
    conn = get_connection(db_path)
    try:
        conn.executescript(SCHEMA_SQL)
        conn.commit()
    finally:
        conn.close()


def seed_demo_data(db_path: Optional[Union[Path, str]] = None) -> None:
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        if conn.execute("SELECT COUNT(*) FROM equipment").fetchone()[0] > 0:
            return
        now = datetime(2026, 5, 18, 10, 30).isoformat(timespec="seconds")
        equipment_rows = [
            ("JSM-POS-101", "POS-терминал АТОЛ Optima 11", "Кассовое оборудование", 12, 42900.0, 8),
            ("JSM-NET-204", "Маршрутизатор MikroTik RB4011iGS+", "Сетевое оборудование", 24, 28500.0, 5),
            ("JSM-SRV-310", "Сервер хранения данных QNAP TS-464", "Серверы и СХД", 36, 74200.0, 3),
            ("JSM-PRN-405", "Принтер этикеток Zebra ZD220t", "Печать и маркировка", 12, 19800.0, 11),
            ("JSM-UPS-502", "ИБП APC Smart-UPS 1500VA", "Электропитание", 24, 51400.0, 4),
            ("JSM-CAM-608", "IP-камера Hikvision DS-2CD2143G2", "Видеонаблюдение", 24, 14600.0, 14),
        ]
        conn.executemany(
            "INSERT INTO equipment(sku, name, category, warranty_months, price_rub, in_stock) VALUES (?,?,?,?,?,?)",
            equipment_rows,
        )
        clients_rows = [
            ("Соколов Дмитрий Игоревич", "ООО «СеверТорг»", "+7 (39191) 5-12-40", "sokolov@severtorg.ru", now),
            ("Морозова Елена Викторовна", "ИП Морозова Е.В.", "+7 (39191) 5-28-11", "morozova@du-market.ru", now),
            ("Кравченко Андрей Павлович", "МУП «ТаймырЛогистик»", "+7 (39191) 5-44-09", "it@taimyrlog.ru", now),
            ("Никитина Ольга Сергеевна", "ООО «АрктикАптека»", "+7 (39191) 5-19-82", "nikitina@arktikfarm.ru", now),
        ]
        conn.executemany(
            "INSERT INTO clients(full_name, company, phone, email, created_at) VALUES (?,?,?,?,?)",
            clients_rows,
        )
        tickets_rows = [
            ("JSM-2026-0001", 1, 1, "repair", "high", "in_progress",
             "Сбой фискального регистратора после обновления прошивки, требуется диагностика USB-порта.",
             "Веселков Р.А.", 4500.0, "2026-05-14T09:15:00", "2026-05-18T11:00:00"),
            ("JSM-2026-0002", 2, 4, "maintenance", "normal", "resolved",
             "Плановая чистка термоголовки и калибровка датчика зазора этикеток.",
             "Веселков Р.А.", 2200.0, "2026-05-15T14:20:00", "2026-05-17T16:45:00"),
            ("JSM-2026-0003", 3, 2, "installation", "critical", "new",
             "Настройка резервного канала VPN и балансировки нагрузки на складе №2.",
             "Петров А.В.", 8900.0, "2026-05-18T08:40:00", "2026-05-18T08:40:00"),
            ("JSM-2026-0004", 4, 5, "repair", "high", "waiting_parts",
             "Замена аккумуляторного блока RBC7, индикатор перегрузки мигает при тесте.",
             "Веселков Р.А.", 12600.0, "2026-05-16T11:05:00", "2026-05-18T09:50:00"),
            ("JSM-2026-0005", 1, 6, "consultation", "low", "closed",
             "Консультация по интеграции видеопотока RTSP в корпоративную систему мониторинга.",
             "Веселков Р.А.", 0.0, "2026-05-12T10:00:00", "2026-05-13T12:15:00"),
        ]
        conn.executemany(
            """INSERT INTO tickets(ticket_number, client_id, equipment_id, issue_type, priority, status,
               description, assigned_engineer, estimated_cost, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            tickets_rows,
        )
        history_rows = [
            (1, None, "new", "Заявка зарегистрирована через веб-портал", "Система", "2026-05-14T09:15:00"),
            (1, "new", "in_progress", "Принято в работу инженером, начата диагностика", "Веселков Р.А.", "2026-05-14T10:30:00"),
            (2, None, "new", "Заявка зарегистрирована", "Система", "2026-05-15T14:20:00"),
            (2, "new", "resolved", "Профилактика выполнена, тестовая печать успешна", "Веселков Р.А.", "2026-05-17T16:45:00"),
            (4, "in_progress", "waiting_parts", "Заказан комплект АКБ RBC7 у поставщика", "Веселков Р.А.", "2026-05-18T09:50:00"),
        ]
        conn.executemany(
            "INSERT INTO ticket_history(ticket_id, old_status, new_status, comment, changed_by, changed_at) VALUES (?,?,?,?,?,?)",
            history_rows,
        )
        integrations_rows = [
            ("telegram_notify", "Telegram-шлюз уведомлений", "https://api.jasmin-dudinka.local/hooks/telegram", "jsm_tg_secret_2026", 1, 3),
            ("erp_1c_sync", "Синхронизация с 1С:Предприятие", "https://erp.jasmin-dudinka.local/api/v1/tickets", "jsm_1c_secret_2026", 1, 5),
            ("crm_webhook", "CRM-коннектор заявок", "https://crm.jasmin-dudinka.local/webhooks/service", "jsm_crm_secret_2026", 1, 3),
        ]
        conn.executemany(
            "INSERT INTO integrations(code, name, endpoint_url, secret_key, is_active, retry_limit) VALUES (?,?,?,?,?,?)",
            integrations_rows,
        )
        conn.commit()
    finally:
        conn.close()
