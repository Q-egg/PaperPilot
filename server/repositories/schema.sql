CREATE TABLE IF NOT EXISTS paper_scopes (
  scope CHAR(64) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
  user_id VARCHAR(96) NOT NULL, project_id VARCHAR(96) NOT NULL
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS paper_memories (
  scope CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  memory_key VARCHAR(160) NOT NULL, body MEDIUMTEXT NOT NULL,
  source TEXT NOT NULL, source_version VARCHAR(255), version BIGINT NOT NULL,
  updated_at DOUBLE NOT NULL, expires_at DOUBLE, invalidated BOOLEAN NOT NULL DEFAULT FALSE,
  PRIMARY KEY (scope, memory_key)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS paper_documents (
  scope CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  doc_id VARCHAR(160) NOT NULL, version CHAR(64) NOT NULL, metadata_json MEDIUMTEXT NOT NULL,
  vector_state VARCHAR(20) NOT NULL DEFAULT 'pending', updated_at DOUBLE NOT NULL,
  PRIMARY KEY (scope, doc_id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS paper_fragments (
  scope CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  evidence_id CHAR(64) NOT NULL, doc_id VARCHAR(160) NOT NULL, ordinal INT NOT NULL,
  section TEXT NOT NULL, page INT NOT NULL, body MEDIUMTEXT NOT NULL,
  PRIMARY KEY (scope, evidence_id), UNIQUE KEY doc_order(scope,doc_id,ordinal)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS paper_index_jobs (
  scope CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  doc_id VARCHAR(160) NOT NULL, revision CHAR(32) NOT NULL, attempts INT NOT NULL DEFAULT 0,
  available_at DOUBLE NOT NULL, PRIMARY KEY(scope,doc_id), KEY due(available_at)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS paper_language_samples (
  scope CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  language VARCHAR(8) NOT NULL, doc_id VARCHAR(160) NOT NULL, evidence_id CHAR(64) NOT NULL,
  PRIMARY KEY(scope,language,doc_id), KEY by_document(scope,doc_id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS paper_citations (
  scope CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  catalog_id CHAR(64) NOT NULL, cite_key VARCHAR(160) NOT NULL, title TEXT NOT NULL,
  doc_id TEXT, version CHAR(64), PRIMARY KEY(scope,catalog_id,cite_key)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS paper_tasks (
  job_id CHAR(32) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
  scope CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  task_id VARCHAR(96) NOT NULL, request_hash CHAR(64) NOT NULL, provider VARCHAR(12) NOT NULL,
  status VARCHAR(20) NOT NULL, plan_version INT NOT NULL, waiting VARCHAR(20),
  generation INT NOT NULL DEFAULT 1, lease_owner CHAR(32), lease_until DOUBLE,
  next_send DOUBLE, crashes INT NOT NULL DEFAULT 0, state_json LONGTEXT NOT NULL,
  created_at DOUBLE NOT NULL, updated_at DOUBLE NOT NULL,
  UNIQUE KEY task_scope(scope,task_id), KEY pending(status,next_send),
  KEY stale(status,lease_until), KEY history(scope,created_at)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS paper_events (
  id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY, job_id CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  kind VARCHAR(32) NOT NULL, payload TEXT NOT NULL, created_at DOUBLE NOT NULL,
  KEY by_task(job_id,id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS rt_gate (id INT PRIMARY KEY) ENGINE=InnoDB;
INSERT IGNORE INTO rt_gate(id) VALUES(1);
CREATE TABLE IF NOT EXISTS rt_events (
    seq BIGINT AUTO_INCREMENT PRIMARY KEY, id CHAR(16) NOT NULL UNIQUE, trace CHAR(32) NOT NULL,
    owner CHAR(64) NOT NULL, project CHAR(64) NOT NULL, parent VARCHAR(32) NOT NULL,
    node VARCHAR(90) NOT NULL, event VARCHAR(48) NOT NULL, started DOUBLE NOT NULL, elapsed DOUBLE NOT NULL,
    status VARCHAR(90) NOT NULL, kind VARCHAR(40) NOT NULL, provider VARCHAR(90) NOT NULL,
    model VARCHAR(90) NOT NULL, operation VARCHAR(90) NOT NULL, attempt INT NOT NULL,
    tokens BIGINT NOT NULL, cost DOUBLE NOT NULL, source VARCHAR(20) NOT NULL, retry_after DOUBLE,
    pid BIGINT NOT NULL, running TINYINT NOT NULL,
    KEY history(trace,seq), KEY quota(kind,provider,started), KEY active(running), KEY by_scope(owner,project)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS rt_waiting (
    id CHAR(16) PRIMARY KEY, trace CHAR(32), owner CHAR(64), project CHAR(64), kind VARCHAR(40),
    provider VARCHAR(90), pid BIGINT, expires DOUBLE
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS rt_breakers (
    target CHAR(64) PRIMARY KEY, opened_until DOUBLE NOT NULL, probe VARCHAR(32) NOT NULL, closed_at DOUBLE NOT NULL
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS rt_cooldowns (
    kind VARCHAR(40), provider VARCHAR(90), ready DOUBLE, PRIMARY KEY (kind, provider)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS rt_writes (
    receipt CHAR(64) PRIMARY KEY, trace CHAR(32) NOT NULL, state VARCHAR(24) NOT NULL,
    owner_attempt CHAR(16) NOT NULL, checksum CHAR(64), updated DOUBLE NOT NULL
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS rt_attempts (
    event_id CHAR(16) PRIMARY KEY, call_id CHAR(16) NOT NULL, http_status INT
) ENGINE=InnoDB;
CREATE OR REPLACE VIEW rt_detailed_events AS
    SELECT rt_events.*,rt_attempts.call_id,rt_attempts.http_status FROM rt_events
    LEFT JOIN rt_attempts ON rt_attempts.event_id=rt_events.id;
