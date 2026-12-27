-- The company behind the website: who works here, what each of them reported, and who may come in.
-- Reports are written by code from the desk's own tables. A manager's report is made from the stored reports
-- of the people directly below, so every figure can be followed down to whoever it came from.

CREATE SCHEMA office;

CREATE TABLE office.staff (
    role        text PRIMARY KEY,
    title       text NOT NULL,
    boss        text REFERENCES office.staff DEFERRABLE INITIALLY DEFERRED,   -- empty: reports to the person
    department  text NOT NULL,
    rank        smallint NOT NULL CHECK (rank BETWEEN 2 AND 5),               -- the person is 1
    joined_at   timestamptz NOT NULL,
    left_at     timestamptz
);

CREATE TABLE office.briefs (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    role      text NOT NULL REFERENCES office.staff,
    at        timestamptz NOT NULL,
    state     text NOT NULL CHECK (state IN ('needs_you', 'look', 'working', 'fine', 'idle')),
    headline  text NOT NULL,
    content   jsonb NOT NULL,
    made_from bigint[] NOT NULL,        -- the reports of the direct subordinates it was made from
    sha256    char(64) NOT NULL
);
CREATE INDEX ON office.briefs (role, id DESC);
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON office.briefs
    FOR EACH STATEMENT EXECUTE FUNCTION audit.refuse_change();

CREATE TABLE office.collected (
    only_one  boolean PRIMARY KEY DEFAULT true CHECK (only_one),
    at        timestamptz NOT NULL
);

-- A pass lets somebody else sign in with the rank of one employee. Only a hash of its key is kept.
CREATE TABLE office.passes (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    role        text NOT NULL REFERENCES office.staff,
    given_to    text NOT NULL CHECK (length(given_to) BETWEEN 1 AND 60),
    key_sha256  char(64) NOT NULL UNIQUE,
    made_at     timestamptz NOT NULL,
    expires_at  timestamptz NOT NULL CHECK (expires_at > made_at),
    ended_at    timestamptz
);

-- The website works as this role for everything in here. It can touch neither trades nor any other table.
DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'qtrader_door') THEN
        CREATE ROLE qtrader_door NOLOGIN;
    END IF;
END $$;
GRANT USAGE ON SCHEMA office, audit TO qtrader_door;
GRANT SELECT, INSERT, UPDATE ON office.staff, office.collected TO qtrader_door;
GRANT SELECT, INSERT ON office.briefs, office.passes TO qtrader_door;
GRANT UPDATE (ended_at) ON office.passes TO qtrader_door;
GRANT EXECUTE ON FUNCTION audit.record(text, text, jsonb) TO qtrader_door;
-- The agents' own role learns when reports were last collected, and nothing else.
GRANT USAGE ON SCHEMA office TO qtrader_app;
GRANT SELECT ON office.collected TO qtrader_app;

-- The database checks the rank too: whoever reads must say who is looking, and gets their own reports and
-- those of everyone below. Nobody named, or a name that is not known, gets nothing.
CREATE FUNCTION office.may_read(wanted text) RETURNS boolean LANGUAGE sql STABLE AS $$
    WITH RECURSIVE up AS (
        SELECT s.role, s.boss FROM office.staff s WHERE s.role = wanted
        UNION
        SELECT s.role, s.boss FROM office.staff s JOIN up ON s.role = up.boss
    )
    SELECT COALESCE(current_setting('qtrader.viewer', true), '') = 'you'
        OR EXISTS (SELECT 1 FROM up WHERE up.role = COALESCE(current_setting('qtrader.viewer', true), ''))
$$;
ALTER TABLE office.briefs ENABLE ROW LEVEL SECURITY;
CREATE POLICY by_rank ON office.briefs FOR SELECT TO qtrader_door USING (office.may_read(role));
CREATE POLICY add ON office.briefs FOR INSERT TO qtrader_door WITH CHECK (true);
