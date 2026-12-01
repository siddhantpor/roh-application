-- GroupMe posts. Run once in Neon, after the notification migrations.
-- Additive only.

-- per event switches, both on by default
ALTER TABLE events ADD COLUMN IF NOT EXISTS groupme_announce boolean NOT NULL DEFAULT TRUE;
ALTER TABLE events ADD COLUMN IF NOT EXISTS groupme_remind boolean NOT NULL DEFAULT TRUE;

-- so the same post doesn't go out twice (kind is 'announce' or 'remind')
CREATE TABLE IF NOT EXISTS event_posts (
    event_id integer NOT NULL REFERENCES events(event_id),
    kind text NOT NULL,
    sent_at timestamp NOT NULL,
    PRIMARY KEY (event_id, kind));

-- admin-editable settings like the groupme bot id, so switching groups
-- doesn't need a redeploy
CREATE TABLE IF NOT EXISTS settings (
    key text PRIMARY KEY,
    value text NOT NULL);
