-- Phase 7: what others post, what the desk wants to post, and the person's answer to each post.

CREATE SCHEMA community;
CREATE SEQUENCE community.round_number;
CREATE TABLE community.rounds (
    id           text PRIMARY KEY CHECK (id ~ '^P-[0-9]{4}-[0-9]{4,}$'),
    run_on       text NOT NULL CHECK (run_on IN ('plan', 'local', 'api')),
    status       text NOT NULL DEFAULT 'reading' CHECK (status IN (
                     'reading', 'writing', 'reviewing', 'rewriting', 'checking', 'done', 'stopped')),
    summary      text,
    problem      text,
    created_at   timestamptz NOT NULL,
    finished_at  timestamptz
);
ALTER TABLE desk.tasks ADD COLUMN round_id text REFERENCES community.rounds;
CREATE INDEX ON desk.tasks (round_id, step);

-- Everything below that has a number of the platform's own was written by strangers.
CREATE TABLE community.leaders (
    id         bigint PRIMARY KEY,
    name       text NOT NULL,
    watched    boolean NOT NULL DEFAULT false,
    opinion    text,                  -- the scout's
    score      jsonb,                 -- worked out by code, at our own prices
    seen_at    timestamptz NOT NULL
);
CREATE TABLE community.signals (
    id         bigint PRIMARY KEY,
    leader_id  bigint NOT NULL REFERENCES community.leaders,
    kind       text NOT NULL CHECK (kind IN ('operation', 'strategy', 'discussion')),
    market     text,                  -- ours, such as US_EQ. NULL if we do not trade there
    symbol     text,
    side       text,
    price      numeric(18, 4),
    quantity   numeric(24, 6),
    title      text,
    content    text NOT NULL,
    at         timestamptz NOT NULL,
    seen_at    timestamptz NOT NULL,
    read_in    text REFERENCES community.rounds,
    idea       text                   -- why the scout thinks it is worth a look
);
CREATE INDEX ON community.signals (leader_id, at);
CREATE TABLE community.inbox (
    id           text PRIMARY KEY,
    kind         text NOT NULL CHECK (kind IN ('reply', 'notice')),
    signal_id    bigint,              -- the post of ours it answers
    author       text,
    content      text NOT NULL,
    at           timestamptz NOT NULL,
    read_in      text REFERENCES community.rounds,
    topic        text,
    summary      text,
    needs_reply  boolean
);

CREATE TABLE community.posts (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    round_id    text NOT NULL REFERENCES community.rounds,
    kind        text NOT NULL CHECK (kind IN ('trade', 'strategy', 'reply')),
    about       text NOT NULL UNIQUE,  -- such as order:12, so that nothing is posted twice
    facts       jsonb NOT NULL,        -- what the writer and the reviewer see
    terms       jsonb NOT NULL,        -- what code puts into the post
    title       text,
    words       text,
    status      text NOT NULL CHECK (status IN ('writing', 'waiting', 'refused', 'skipped')),
    note        text,
    created_at  timestamptz NOT NULL
);
-- The person's answer, for exactly the text they saw.
CREATE TABLE community.answers (
    post_id         bigint PRIMARY KEY REFERENCES community.posts,
    approved        boolean NOT NULL,
    payload_sha256  char(64) NOT NULL,
    at              timestamptz NOT NULL
);
CREATE TABLE community.sendings (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    post_id      bigint NOT NULL REFERENCES community.posts,
    at           timestamptz NOT NULL,
    result       text NOT NULL CHECK (result IN ('sending', 'sent', 'refused', 'unknown', 'not_sent')),
    external_id  bigint,
    detail       text
);
CREATE UNIQUE INDEX sent_once ON community.sendings (post_id) WHERE result = 'sent';

-- A trade of someone else that the person wants the desk to look at. The next cycle takes it in.
CREATE TABLE community.copies (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    signal_id  bigint NOT NULL UNIQUE REFERENCES community.signals,
    asked_at   timestamptz NOT NULL,
    cycle_id   text REFERENCES desk.cycles
);

CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON community.answers
    FOR EACH STATEMENT EXECUTE FUNCTION audit.refuse_change();

-- The program with the agents can write drafts. It can neither approve nor send one, nor ask for a copy.
GRANT USAGE ON SCHEMA community TO qtrader_app;
GRANT USAGE ON SEQUENCE community.round_number TO qtrader_app;
GRANT SELECT ON ALL TABLES IN SCHEMA community TO qtrader_app;
GRANT INSERT, UPDATE ON community.rounds TO qtrader_app;
GRANT INSERT, UPDATE (round_id, title, words, status, note) ON community.posts TO qtrader_app;
GRANT UPDATE (watched, opinion) ON community.leaders TO qtrader_app;
GRANT UPDATE (read_in, idea) ON community.signals TO qtrader_app;
GRANT UPDATE (read_in, topic, summary, needs_reply) ON community.inbox TO qtrader_app;
GRANT UPDATE (cycle_id) ON community.copies TO qtrader_app;
GRANT INSERT, UPDATE ON community.leaders, community.signals, community.inbox, community.sendings TO qtrader_money;
GRANT INSERT ON community.answers, community.copies TO qtrader_money;
