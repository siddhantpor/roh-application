-- In-app notifications. Run once in the Neon SQL editor (same as migrate_checkin.sql).
--
-- One row per person per message. Ten approved members and one new event means
-- ten rows, because "read" is per person: Maya opening her notifications page
-- must not mark Jordan's as read.

CREATE TABLE IF NOT EXISTS notifications (
    notification_id SERIAL PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES accounts(user_id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,              -- new_event / event_updated / hours_reviewed / approved
                                           --   / pending_account / hours_to_review
    title      TEXT NOT NULL,              -- shown on /notifications, e.g. "New event: Coat Drive"
    body       TEXT NOT NULL DEFAULT '',   -- second line, e.g. date/time/place. may be empty
    link       TEXT NOT NULL DEFAULT '',   -- where tapping it goes, e.g. /member/events/12
    event_id   INTEGER REFERENCES events(event_id) ON DELETE SET NULL,  -- so the strip can say "3 new events"
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    read_at    TIMESTAMPTZ                 -- NULL = unread
);

-- The two lookups we do: "unread rows for this person" (badge, strip) and
-- "latest rows for this person" (the page). Partial index keeps the unread one tiny.
CREATE INDEX IF NOT EXISTS notifications_unread ON notifications (user_id) WHERE read_at IS NULL;
CREATE INDEX IF NOT EXISTS notifications_latest ON notifications (user_id, created_at DESC);
