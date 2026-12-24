"""Newsroom monitor: feeds, items, stories, watch list, briefings and searches."""

from alembic import op

revision = "newsroom_monitor_01"
down_revision = "0001"

TABLES = ("sources", "stories", "items", "watch", "uploads", "briefings", "searches")


def upgrade() -> None:
    op.execute("""
    CREATE TABLE newsroom_monitor_sources (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        name text NOT NULL,
        url text NOT NULL, -- empty for a source that comes from files
        active boolean NOT NULL DEFAULT true,
        run int NOT NULL DEFAULT 0, -- only the job with this number may read the feed
        failures int NOT NULL DEFAULT 0,
        requested_at timestamptz,
        last_checked timestamptz,
        removed_until timestamptz, -- entries up to here made room for newer ones and must not return
        last_error text
    );
    CREATE UNIQUE INDEX ON newsroom_monitor_sources (org_id, lower(name));
    CREATE UNIQUE INDEX ON newsroom_monitor_sources (org_id, url) WHERE url <> '';

    CREATE TABLE newsroom_monitor_stories (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'followed', 'archived')),
        version int NOT NULL DEFAULT 0,
        title text NOT NULL DEFAULT '',
        first_at timestamptz NOT NULL DEFAULT now(),
        latest_at timestamptz NOT NULL DEFAULT now(),
        item_count int NOT NULL DEFAULT 0,
        sources text[] NOT NULL DEFAULT '{}',
        independent_texts int NOT NULL DEFAULT 0,
        development_count int NOT NULL DEFAULT 0,
        unseen int NOT NULL DEFAULT 0,
        watch_hits text[] NOT NULL DEFAULT '{}',
        score int NOT NULL GENERATED ALWAYS AS (
            2 * independent_texts + least(unseen, 5) + CASE WHEN cardinality(watch_hits) > 0 THEN 5 ELSE 0 END
            + CASE WHEN status = 'followed' THEN 3 ELSE 0 END) STORED
    );
    CREATE INDEX ON newsroom_monitor_stories (org_id, score DESC, latest_at DESC, id DESC);
    CREATE INDEX ON newsroom_monitor_stories (org_id, latest_at);

    CREATE TABLE newsroom_monitor_items (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        source_id uuid NOT NULL REFERENCES newsroom_monitor_sources ON DELETE CASCADE,
        story_id uuid REFERENCES newsroom_monitor_stories ON DELETE CASCADE,
        guid text NOT NULL,
        digest text NOT NULL,
        revision int NOT NULL,
        title text NOT NULL,
        summary text NOT NULL,
        url text NOT NULL,
        published timestamptz NOT NULL,
        seen boolean NOT NULL DEFAULT false,
        developments jsonb NOT NULL DEFAULT '[]',
        terms text[] NOT NULL,
        embedding vector(384),
        UNIQUE (source_id, guid, digest)
    );
    CREATE INDEX ON newsroom_monitor_items (org_id, published);
    CREATE INDEX ON newsroom_monitor_items (story_id, published);
    CREATE INDEX ON newsroom_monitor_items (org_id, published, id) WHERE story_id IS NULL;
    CREATE INDEX ON newsroom_monitor_items (org_id, id) WHERE embedding IS NULL;

    CREATE TABLE newsroom_monitor_watch (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        term text NOT NULL
    );
    CREATE UNIQUE INDEX ON newsroom_monitor_watch (org_id, lower(term));

    CREATE TABLE newsroom_monitor_uploads (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        file_name text NOT NULL,
        name text NOT NULL,
        data bytea, -- removed when it has been read
        status text NOT NULL DEFAULT 'working' CHECK (status IN ('working', 'ready', 'failed')),
        source text,
        added int NOT NULL DEFAULT 0,
        error text
    );
    CREATE INDEX ON newsroom_monitor_uploads (org_id, id);

    CREATE TABLE newsroom_monitor_briefings (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        status text NOT NULL DEFAULT 'working'
            CHECK (status IN ('working', 'review', 'approved', 'rejected', 'failed')),
        run int NOT NULL DEFAULT 1,
        hours int NOT NULL,
        max_stories int NOT NULL,
        use_ai boolean NOT NULL,
        note text NOT NULL DEFAULT '',
        content jsonb NOT NULL DEFAULT '{}',
        error text,
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        handled_by text
    );
    CREATE INDEX ON newsroom_monitor_briefings (org_id, id DESC);

    CREATE TABLE newsroom_monitor_searches (
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        text text NOT NULL,
        embedding vector(384), -- empty while a job works on it
        created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (org_id, text)
    );
    """)
    for table in TABLES:
        op.execute(f"""
        ALTER TABLE newsroom_monitor_{table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY own_organization ON newsroom_monitor_{table} TO app
            USING (org_id = nullif(current_setting('app.org_id', true), '')::uuid)
            WITH CHECK (org_id = nullif(current_setting('app.org_id', true), '')::uuid);
        """)


def downgrade() -> None:
    op.execute("""
    DROP TABLE newsroom_monitor_searches, newsroom_monitor_briefings, newsroom_monitor_uploads,
        newsroom_monitor_watch, newsroom_monitor_items, newsroom_monitor_stories, newsroom_monitor_sources
    """)
