-- P0.3D.1 — Multi-Fact Relationship Evidence Schema Proposal
--
-- Design checkpoint only. DO NOT execute against production databases.
-- No SQLAlchemy, no Alembic, Python sqlite3 only.
--
-- This file is additive: it introduces a new `relationship_evidence` table
-- and provides idempotent forward-migration SQL plus a rollback. Existing
-- `source_fact_id`/`target_fact_id` columns on `entity_relationships` are
-- retained untouched (backward compatible; never removed here).
--
-- Related design doc: research/holographic_v2/mutation/P0.3D.1-evidence-design.md
-- Implementation plan: research/holographic_v2/mutation/implementation-plan.md

-- ===========================================================================
-- 1. NEW TABLE: relationship_evidence (additive; safe on existing databases)
-- ===========================================================================
--
-- One row per (relationship, fact, role): a fact's support for one side of
-- a namespaced relationship edge. `role` is 'source' or 'target' — which
-- entity of the edge the fact supports.
--
-- Namespace enforcement (design requirement): `namespace` must equal both
-- `entity_relationships.namespace` and `facts.namespace`. SQLite does not
-- support subqueries in CHECK constraints, so namespace equality is enforced
-- in application logic at insert time (see P0.3D.1 design doc section 4).
--
-- Idempotent evidence insertion: UNIQUE(relationship_id, fact_id, role) means
-- re-recording the same fact for the same role on the same edge is a no-op
-- (INSERT OR IGNORE), never a duplicate row.

CREATE TABLE IF NOT EXISTS relationship_evidence (
    evidence_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    relationship_id INTEGER NOT NULL
        REFERENCES entity_relationships(relationship_id) ON DELETE CASCADE,
    fact_id        INTEGER NOT NULL
        REFERENCES facts(fact_id) ON DELETE CASCADE,
    role           TEXT NOT NULL CHECK (role IN ('source', 'target')),
    namespace      TEXT NOT NULL DEFAULT '',
    confidence     REAL DEFAULT 1.0,
    created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (relationship_id, fact_id, role)
);

-- Edge -> its evidence (used when evaluating whether an edge is active).
CREATE INDEX IF NOT EXISTS idx_relationship_evidence_relationship
    ON relationship_evidence(relationship_id);

-- Fact -> its evidence (used by forget/supersede invalidation and by the
-- staging restore tombstone sweep).
CREATE INDEX IF NOT EXISTS idx_relationship_evidence_fact
    ON relationship_evidence(fact_id);

-- Namespace-scoped sweeps (restore, cross-namespace protection).
CREATE INDEX IF NOT EXISTS idx_relationship_evidence_namespace
    ON relationship_evidence(namespace);

-- Database-level namespace consistency: an evidence row's namespace must match
-- both its relationship's namespace and its fact's namespace. SQLite CHECK
-- constraints cannot do subqueries, so this is enforced with a BEFORE INSERT
-- trigger, backed by application-level validation in upsert_relationship.
-- The trigger raises ABORT on any cross-namespace insert.
CREATE TRIGGER IF NOT EXISTS relationship_evidence_namespace_consistent
BEFORE INSERT ON relationship_evidence
BEGIN
    SELECT CASE
        WHEN NEW.namespace <> COALESCE((
            SELECT er.namespace FROM entity_relationships er
            WHERE er.relationship_id = NEW.relationship_id
        ), '')
         OR NEW.namespace <> COALESCE((
            SELECT f.namespace FROM facts f
            WHERE f.fact_id = NEW.fact_id
        ), '')
        THEN RAISE(ABORT, 'relationship_evidence.namespace must match entity_relationships.namespace and facts.namespace')
    END;
END;

-- ===========================================================================
-- 2. FORWARD MIGRATION: carry existing evidence forward, fabricate nothing
-- ===========================================================================
--
-- Run once, inside a transaction, on any database that already has
-- `entity_relationships` with `source_fact_id`/`target_fact_id` populated.
-- Only values already present in the database are carried over; NULL columns
-- produce no evidence row (no synthetic/historical evidence is invented).
--
-- Idempotent: safe to re-run because of UNIQUE(relationship_id, fact_id, role).

INSERT OR IGNORE INTO relationship_evidence
    (relationship_id, fact_id, role, namespace, confidence, created_at)
SELECT
    er.relationship_id,
    er.source_fact_id,
    'source',
    er.namespace,
    1.0,
    er.created_at
FROM entity_relationships er
JOIN facts f ON f.fact_id = er.source_fact_id AND f.namespace = er.namespace
WHERE er.source_fact_id IS NOT NULL;

INSERT OR IGNORE INTO relationship_evidence
    (relationship_id, fact_id, role, namespace, confidence, created_at)
SELECT
    er.relationship_id,
    er.target_fact_id,
    'target',
    er.namespace,
    1.0,
    er.created_at
FROM entity_relationships er
JOIN facts f ON f.fact_id = er.target_fact_id AND f.namespace = er.namespace
WHERE er.target_fact_id IS NOT NULL;

-- ===========================================================================
-- 3. ROLLBACK: fully reversible (additive table only)
-- ===========================================================================
--
-- Returns the system to single-evidence behavior ONLY if no new evidence has
-- been accumulated since the forward migration ran. source_fact_id/
-- target_fact_id columns on entity_relationships were never modified or
-- removed, so evidence carried forward by the migration can be dropped without
-- losing what the migration itself copied. HOWEVER: any NEW evidence rows
-- inserted after migration (via upsert_relationship) exist ONLY in
-- relationship_evidence and have no counterpart in the legacy columns. Dropping
-- the table after new evidence accumulates is NOT lossless -- those rows would
-- be permanently lost. Rollback is therefore safe only before the cutover
-- point, or when the operator accepts loss of post-migration evidence.

-- DROP TABLE relationship_evidence;
-- DROP INDEX IF EXISTS idx_relationship_evidence_relationship;
-- DROP INDEX IF EXISTS idx_relationship_evidence_fact;
-- DROP INDEX IF EXISTS idx_relationship_evidence_namespace;

-- ===========================================================================
-- 4. VALIDATION QUERIES (read-only; for diagnostics / staging validation)
-- ===========================================================================

-- Orphan evidence: rows whose relationship no longer exists.
-- SELECT COUNT(*) FROM relationship_evidence re
-- WHERE NOT EXISTS (SELECT 1 FROM entity_relationships er
--                   WHERE er.relationship_id = re.relationship_id);

-- Orphan evidence: rows whose fact no longer exists.
-- SELECT COUNT(*) FROM relationship_evidence re
-- WHERE NOT EXISTS (SELECT 1 FROM facts f WHERE f.fact_id = re.fact_id);

-- Namespace mismatch (application-level invariant; should be zero):
-- evidence.namespace must equal the relationship's namespace and the fact's
-- namespace. Cross-table equality cannot be a SQLite CHECK, so this is a
-- diagnostic query.
-- SELECT COUNT(*) FROM relationship_evidence re
-- JOIN entity_relationships er ON er.relationship_id = re.relationship_id
-- JOIN facts f ON f.fact_id = re.fact_id
-- WHERE re.namespace <> er.namespace OR re.namespace <> f.namespace;

-- Edge active iff supported by >= 1 active evidence fact:
-- SELECT er.relationship_id
-- FROM entity_relationships er
-- LEFT JOIN relationship_evidence re ON re.relationship_id = er.relationship_id
-- LEFT JOIN facts f ON f.fact_id = re.fact_id AND f.status = 'active'
-- WHERE er.namespace = ?
--   AND er.source_entity_id = ?
--   AND er.target_entity_id = ?
--   AND er.relationship_type = ?
-- GROUP BY er.relationship_id
-- HAVING COUNT(f.fact_id) > 0;
