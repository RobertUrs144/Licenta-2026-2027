-- Times are set by the server unless noted. Hashes are SHA-256 in hex, except password_hash (Argon2id).

CREATE TABLE users (
    id uuid PRIMARY KEY,
    username text NOT NULL UNIQUE,          -- lower case
    name text NOT NULL,                     -- shown to the other caregivers of a device
    password_hash text NOT NULL,
    created_at timestamptz NOT NULL
);

CREATE TABLE sessions (
    token_hash text PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users ON DELETE CASCADE,
    created_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL,
    push_token text                         -- here, so that a logout also stops the notifications
);
CREATE INDEX ON sessions (user_id);

CREATE TABLE devices (
    id uuid PRIMARY KEY,
    name text NOT NULL,
    key_hash text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL,
    last_seen_at timestamptz,
    offline_notified_at timestamptz         -- empty again after the next contact
);

CREATE TABLE links (
    device_id uuid NOT NULL REFERENCES devices ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES users ON DELETE CASCADE,
    is_owner boolean NOT NULL,
    created_at timestamptz NOT NULL,
    PRIMARY KEY (device_id, user_id)
);
CREATE INDEX ON links (user_id);
CREATE UNIQUE INDEX one_owner ON links (device_id) WHERE is_owner;

CREATE TABLE pairing_codes (
    code_hash text PRIMARY KEY,
    device_id uuid NOT NULL REFERENCES devices ON DELETE CASCADE,
    makes_owner boolean NOT NULL,
    expires_at timestamptz NOT NULL
);

CREATE TABLE incidents (
    id uuid PRIMARY KEY,                    -- made on the edge
    device_id uuid NOT NULL REFERENCES devices ON DELETE CASCADE,
    fall_at timestamptz NOT NULL,           -- the next four are times of the edge
    detected_at timestamptz NOT NULL,
    escalated_at timestamptz,
    ok_at timestamptz,
    received_at timestamptz NOT NULL,
    alerted_at timestamptz,                 -- the escalation was sent out; empty: still to be sent
    state text NOT NULL CHECK (state IN ('detected', 'dismissed', 'escalated', 'handled', 'closed')),
    handled_by uuid REFERENCES users ON DELETE SET NULL,
    handled_at timestamptz,
    closed_by uuid REFERENCES users ON DELETE SET NULL,
    closed_at timestamptz,
    clip_uploaded_at timestamptz,
    clip_deleted_at timestamptz
);
CREATE INDEX ON incidents (device_id, detected_at DESC);
