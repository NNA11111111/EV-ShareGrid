-- Ticket 19 (EV-T13): SSE /api/v1/notifications/stream qua LISTEN/NOTIFY.
-- Mỗi notification mới phát pg_notify('evsg_notification', {"user_id", "notif_id"}) khi transaction
-- commit; mỗi tiến trình backend LISTEN một kết nối và đánh thức luồng SSE của đúng người dùng,
-- nên chạy được với nhiều worker uvicorn. Mọi chỗ ghi notification (route, worker, sweeper) đều được phủ.
-- Đồng bộ với schema_19_tables.sql; chạy lại được trên DB mới đã có thay đổi.

CREATE OR REPLACE FUNCTION notify_notification_insert() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify(
        'evsg_notification',
        json_build_object('user_id', NEW.user_id, 'notif_id', NEW.notif_id)::text
    );
    RETURN NEW;
END;
$$;

CREATE OR REPLACE TRIGGER trg_notification_notify
    AFTER INSERT ON notification
    FOR EACH ROW EXECUTE FUNCTION notify_notification_insert();
