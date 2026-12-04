-- Enable pgvector extension
CREATE EXTENSION IF NOT EXISTS vector;

-- Create Schemas
CREATE SCHEMA IF NOT EXISTS identity;
CREATE SCHEMA IF NOT EXISTS conversation;
CREATE SCHEMA IF NOT EXISTS incident;

-- Table: identity.users
CREATE TABLE IF NOT EXISTS identity.users (
    user_id BIGSERIAL PRIMARY KEY,
    user_name VARCHAR(100) NOT NULL,
    user_role VARCHAR(50) NOT NULL,
    password VARCHAR(255),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Table: conversation.conversations
CREATE TABLE IF NOT EXISTS conversation.conversations (
    conversation_id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    title VARCHAR(120) NOT NULL DEFAULT 'New Incident Session',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT fk_conversations_user
        FOREIGN KEY (user_id)
        REFERENCES identity.users(user_id)
        ON DELETE CASCADE
);

-- Table: conversation.messages
CREATE TABLE IF NOT EXISTS conversation.messages (
    message_id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    conversation_id BIGINT,
    role VARCHAR(20) NOT NULL,
    source VARCHAR(20) NOT NULL DEFAULT 'text',
    route VARCHAR(30),
    content TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT fk_messages_user
        FOREIGN KEY (user_id)
        REFERENCES identity.users(user_id)
        ON DELETE CASCADE,

    CONSTRAINT fk_messages_conversation
        FOREIGN KEY (conversation_id)
        REFERENCES conversation.conversations(conversation_id)
        ON DELETE CASCADE,

    CONSTRAINT chk_message_role
        CHECK (role IN ('user', 'assistant'))
);

-- Table: incident.incidents
CREATE TABLE IF NOT EXISTS incident.incidents (
    id BIGSERIAL PRIMARY KEY,
    incident_id VARCHAR(30) NOT NULL UNIQUE,
    short_description TEXT NOT NULL,
    description TEXT,
    category VARCHAR(100),
    subcategory VARCHAR(100),
    assignment_group VARCHAR(150),
    assigned_to VARCHAR(150),
    criticality SMALLINT,
    criticality_description TEXT,
    state VARCHAR(50) NOT NULL,
    opened_at TIMESTAMPTZ,
    closed_at TIMESTAMPTZ,
    opened_by VARCHAR(150),
    closed_by VARCHAR(150),
    resolution TEXT,
    root_cause_analysis TEXT,
    service VARCHAR(150),
    document_text TEXT,
    embedding VECTOR(768),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT chk_incident_criticality
        CHECK (criticality IS NULL OR criticality BETWEEN 1 AND 4),

    CONSTRAINT chk_incident_state
        CHECK (
            state IN (
                'Open',
                'In Progress',
                'Pending',
                'Closed'
            )
        )
);

-- Indexing for Incidents
CREATE INDEX IF NOT EXISTS idx_incidents_category ON incident.incidents(category);
CREATE INDEX IF NOT EXISTS idx_incidents_subcategory ON incident.incidents(subcategory);
CREATE INDEX IF NOT EXISTS idx_incidents_service ON incident.incidents(service);
CREATE INDEX IF NOT EXISTS idx_incidents_state ON incident.incidents(state);
CREATE INDEX IF NOT EXISTS idx_incidents_criticality ON incident.incidents(criticality);
CREATE INDEX IF NOT EXISTS idx_incidents_assignment_group ON incident.incidents(assignment_group);

-- Indexing for Conversation
CREATE INDEX IF NOT EXISTS idx_conversations_user_updated ON conversation.conversations(user_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_user_id ON conversation.messages(user_id);
CREATE INDEX IF NOT EXISTS idx_messages_user_created ON conversation.messages(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_messages_conv_created ON conversation.messages(conversation_id, created_at, message_id);

-- Table: incident.kb_chunks (SOP runbooks + chunked historical incidents, 768-dim)
CREATE TABLE IF NOT EXISTS incident.kb_chunks (
    chunk_id BIGSERIAL PRIMARY KEY,
    source_type VARCHAR(30) NOT NULL,
    source_id VARCHAR(60) NOT NULL,
    title TEXT NOT NULL,
    chunk_text TEXT NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    embedding VECTOR(768),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT chk_kb_source_type
        CHECK (source_type IN ('SOP', 'INCIDENT')),
    CONSTRAINT uq_kb_source_chunk
        UNIQUE (source_type, source_id)
);

CREATE INDEX IF NOT EXISTS idx_kb_chunks_source_type ON incident.kb_chunks(source_type);
CREATE INDEX IF NOT EXISTS idx_kb_chunks_source_id ON incident.kb_chunks(source_id);

-- Table: incident.incident_audit (before/after JSONB snapshots + rollback tracking)
CREATE TABLE IF NOT EXISTS incident.incident_audit (
    audit_id BIGSERIAL PRIMARY KEY,
    incident_id VARCHAR(30) NOT NULL,
    action VARCHAR(30) NOT NULL,
    actor VARCHAR(100) NOT NULL,
    reason TEXT,
    before_data JSONB NOT NULL,
    after_data JSONB NOT NULL,
    rolled_back BOOLEAN NOT NULL DEFAULT FALSE,
    rollback_of_id BIGINT REFERENCES incident.incident_audit(audit_id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT chk_audit_action
        CHECK (action IN ('CREATE', 'UPDATE', 'DELETE', 'ROLLBACK'))
);

CREATE INDEX IF NOT EXISTS idx_audit_incident_id ON incident.incident_audit(incident_id);
CREATE INDEX IF NOT EXISTS idx_audit_created_at ON incident.incident_audit(created_at DESC);

-- Table: incident.incident_worknotes (common across all states + state-change reasons)
CREATE TABLE IF NOT EXISTS incident.incident_worknotes (
    note_id BIGSERIAL PRIMARY KEY,
    incident_id VARCHAR(30) NOT NULL,
    note_type VARCHAR(30) NOT NULL DEFAULT 'WORKNOTE',
    state_at_entry VARCHAR(50),
    reason TEXT,
    worknote TEXT NOT NULL,
    author VARCHAR(100) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT fk_worknotes_incident
        FOREIGN KEY (incident_id)
        REFERENCES incident.incidents(incident_id)
        ON DELETE CASCADE,

    CONSTRAINT chk_worknote_type
        CHECK (note_type IN ('WORKNOTE', 'STATE_CHANGE', 'WORKAROUND', 'RESOLUTION'))
);

CREATE INDEX IF NOT EXISTS idx_worknotes_incident_created
    ON incident.incident_worknotes(incident_id, created_at DESC, note_id DESC);

-- Create Roles
DO $$ 
BEGIN
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'incident_app') THEN
        CREATE ROLE incident_app LOGIN PASSWORD 'app_password';
    END IF;
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'incident_ai') THEN
        CREATE ROLE incident_ai LOGIN PASSWORD 'ai_password';
    END IF;
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'incident_ingest') THEN
        CREATE ROLE incident_ingest LOGIN PASSWORD 'ingest_password';
    END IF;
END $$;

-- Grant permissions to roles
GRANT ALL ON SCHEMA identity, conversation, incident TO postgres, incident_app, incident_ai, incident_ingest;
GRANT ALL ON ALL TABLES IN SCHEMA identity, conversation, incident TO postgres, incident_app, incident_ai, incident_ingest;
GRANT ALL ON ALL SEQUENCES IN SCHEMA identity, conversation, incident TO postgres, incident_app, incident_ai, incident_ingest;
