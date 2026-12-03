import json
import logging
from typing import Dict, List

from database import ensure_schema, get_connection
from gemini_client import generate_embeddings_batch

logger = logging.getLogger("incident_backend.sop_kb")

SRE_SOPS: List[Dict[str, str]] = [
    {
        "source_id": "SOP-K8S-01",
        "title": "Kubernetes CrashLoopBackOff & OOMKilled Triage",
        "category": "Container",
        "service": "Kubernetes",
        "content": (
            "SOP-K8S-01: Kubernetes CrashLoopBackOff & OOMKilled Triage. "
            "1. Inspect pod exit code via `kubectl describe pod <pod> -n <ns>` and check `Last State: Terminated (Reason: OOMKilled, Exit Code: 137)`. "
            "2. Check previous container logs `kubectl logs <pod> --previous --tail=100` for heap allocation spikes or missing ConfigMap/Secret env vars. "
            "3. Verify livenessProbe initialDelaySeconds and memory requests/limits in deployment spec. "
            "4. Mitigation: Increase container memory limit by 25-50% or tune JVM/Node heap flags (`-XX:MaxRAMPercentage=75.0`), then perform a rolling restart and monitor pod readiness."
        ),
    },
    {
        "source_id": "SOP-DB-02",
        "title": "PostgreSQL / RDS Connection Pool Exhaustion & Deadlock Mitigation",
        "category": "Software",
        "service": "PostgreSQL",
        "content": (
            "SOP-DB-02: PostgreSQL & RDS Connection Pool Exhaustion & Deadlocks. "
            "1. Query `pg_stat_activity` for idle-in-transaction sessions or lock waits (`wait_event_type = 'Lock'`). "
            "2. Identify blocking PIDs using `pg_blocking_pids(pid)` and terminate long-stuck idle queries with `pg_terminate_backend(pid)` after confirming with service owner. "
            "3. Check PgBouncer / HikariCP pool saturation (`max_connections` vs active clients). "
            "4. Mitigation: Enforce `idle_in_transaction_session_timeout = '60s'`, recycle leaked connection pools, and scale read replicas if read QPS exceeds 80% CPU."
        ),
    },
    {
        "source_id": "SOP-EC2-03",
        "title": "AWS EC2 Unreachable / Status Check Failure Recovery",
        "category": "Cloud",
        "service": "AWS EC2",
        "content": (
            "SOP-EC2-03: AWS EC2 Unreachable & Status Check Failure Recovery. "
            "1. Differentiate System Status Check failure (AWS underlying hardware) vs Instance Status Check failure (OS kernel panic, full root volume, or broken network interface). "
            "2. Inspect EC2 Serial Console / System Log for disk full (`/dev/nvme0n1p1 100%`) or sshd/cloud-init failures. "
            "3. Verify Security Group ingress rules, NACL, and Elastic IP / Target Group health status. "
            "4. Mitigation: For System Check failure, stop and start the instance to migrate to healthy host hardware (or trigger Auto Scaling replacement). For disk full, expand EBS volume and extend filesystem via SSM."
        ),
    },
    {
        "source_id": "SOP-CACHE-04",
        "title": "Redis Cluster OOM & Eviction Storm Runbook",
        "category": "Cloud",
        "service": "Redis",
        "content": (
            "SOP-CACHE-04: Redis Cluster OOM & Eviction Storm. "
            "1. Run `INFO memory` and `INFO stats` to check `used_memory_rss`, `evicted_keys`, and `keyspace_misses`. "
            "2. Identify hot or oversized keys with `redis-cli --bigkeys` without blocking production (`SCAN` based). "
            "3. Verify `maxmemory-policy` (`allkeys-lru` vs `volatile-ttl`) and ensure session keys have explicit TTLs. "
            "4. Mitigation: Flush non-critical cache prefixes or scale shard memory tier, and enable jittered TTLs to prevent cache stampedes."
        ),
    },
    {
        "source_id": "SOP-CICD-05",
        "title": "CI/CD Pipeline Canary Failure & Automated Rollback Protocol",
        "category": "DevOps",
        "service": "CI/CD",
        "content": (
            "SOP-CICD-05: CI/CD Pipeline Failure & Canary Rollback. "
            "1. Check pipeline stage logs for artifact checksum mismatches, failing integration smoke tests, or container registry auth errors (401/403). "
            "2. If a canary deployment exceeds 2% HTTP 5xx error budget or p99 latency > 800ms within 5 minutes, abort rollout immediately. "
            "3. Mitigation: Execute `kubectl rollout undo deployment/<svc>` or revert the ArgoCD/GitOps commit, pin last-known-good image digest, and attach build ID to the incident ticket."
        ),
    },
    {
        "source_id": "SOP-TLS-06",
        "title": "Ingress TLS Certificate Expiry & Secret Rotation",
        "category": "DevOps",
        "service": "API Gateway",
        "content": (
            "SOP-TLS-06: Ingress TLS Certificate Expiry & Secret Rotation. "
            "1. Validate live certificate chain using `openssl s_client -connect <host>:443 -servername <host>`. "
            "2. Check cert-manager Certificate and Challenge resources (`kubectl get certificate,order,challenge -A`) for ACME DNS-01 or HTTP-01 rate limits. "
            "3. Mitigation: Renew or re-issue TLS secret in Kubernetes/ACM, reload Ingress controller, and verify zero TLS handshake errors across edge nodes."
        ),
    },
    {
        "source_id": "SOP-API-07",
        "title": "Microservice 504 Gateway Timeout & Circuit Breaker Reset",
        "category": "Software",
        "service": "Microservices",
        "content": (
            "SOP-API-07: Microservice 504 Gateway Timeout & Downstream Cascading Latency. "
            "1. Inspect distributed traces (OpenTelemetry/Cloud Trace) to pinpoint which downstream dependency is stalling past ingress timeout (typically 30s/60s). "
            "2. Check thread-pool / async worker saturation and upstream retry storms amplifying load. "
            "3. Mitigation: Enable circuit breaker / shed non-essential load, disable aggressive client retries without exponential backoff, and scale downstream replicas."
        ),
    },
    {
        "source_id": "SOP-INC-08",
        "title": "P1/Critical Incident Escalation & Safe Closure Policy",
        "category": "DevOps",
        "service": "ITSM Governance",
        "content": (
            "SOP-INC-08: P1/Critical Incident Governance & Safe Closure Policy. "
            "1. Before closing any Open or In Progress incident, verify service health metrics have remained green for at least 15 minutes. "
            "2. Mandatory fields for closure: root_cause_analysis and resolution summary must be populated with concrete actions taken. "
            "3. All voice-driven ticket mutations MUST pass through two-phase confirmation (propose_incident_update -> human approval -> commit_incident_update) with immutable before/after audit logging and rollback readiness."
        ),
    },
]


def seed_sops_and_kb(reembed_incidents: bool = False) -> Dict[str, int]:
    """
    Seed SRE SOPs and sync historical incidents into incident.kb_chunks (768-dim)
    and optionally re-embed incident.incidents using Vertex AI gemini-embedding-001.
    """
    ensure_schema()
    sop_embedded = 0
    inc_embedded = 0
    kb_inc_synced = 0

    with get_connection() as conn:
        with conn.cursor() as cur:
            # 1. Seed / upsert SRE SOPs
            sop_texts = [s["content"] for s in SRE_SOPS]
            sop_vectors = generate_embeddings_batch(sop_texts, task_type="RETRIEVAL_DOCUMENT")

            for sop, vec in zip(SRE_SOPS, sop_vectors):
                cur.execute(
                    """
                    INSERT INTO incident.kb_chunks
                        (source_type, source_id, title, chunk_text, metadata, embedding)
                    VALUES
                        ('SOP', %s, %s, %s, %s::jsonb, %s)
                    ON CONFLICT (source_type, source_id)
                    DO UPDATE SET
                        title = EXCLUDED.title,
                        chunk_text = EXCLUDED.chunk_text,
                        metadata = EXCLUDED.metadata,
                        embedding = EXCLUDED.embedding;
                    """,
                    (
                        sop["source_id"],
                        sop["title"],
                        sop["content"],
                        json.dumps({"category": sop["category"], "service": sop["service"]}),
                        vec,
                    ),
                )
                sop_embedded += 1
            conn.commit()
            logger.info(f"Seeded {sop_embedded} SOPs into incident.kb_chunks")

            # 2. Re-embed incident.incidents if requested or missing
            if reembed_incidents:
                cur.execute(
                    """
                    SELECT incident_id, COALESCE(document_text, short_description)
                    FROM incident.incidents
                    ORDER BY incident_id;
                    """
                )
            else:
                cur.execute(
                    """
                    SELECT incident_id, COALESCE(document_text, short_description)
                    FROM incident.incidents
                    WHERE embedding IS NULL
                    ORDER BY incident_id;
                    """
                )
            inc_rows = cur.fetchall()
            if inc_rows:
                logger.info(f"Generating 768-dim Gemini embeddings for {len(inc_rows)} incidents...")
                texts = [row[1] or "" for row in inc_rows]
                vectors = generate_embeddings_batch(texts, task_type="RETRIEVAL_DOCUMENT", batch_size=50)
                for (inc_id, _), vec in zip(inc_rows, vectors):
                    cur.execute(
                        "UPDATE incident.incidents SET embedding = %s WHERE incident_id = %s;",
                        (vec, inc_id),
                    )
                    inc_embedded += 1
                conn.commit()
                logger.info(f"Updated {inc_embedded} incident embeddings in incident.incidents")

            # 3. Sync incident summaries into incident.kb_chunks (reusing existing 768d embeddings!)
            cur.execute(
                """
                INSERT INTO incident.kb_chunks
                    (source_type, source_id, title, chunk_text, metadata, embedding)
                SELECT
                    'INCIDENT',
                    incident_id,
                    short_description,
                    COALESCE(document_text, short_description),
                    jsonb_build_object(
                        'category', category,
                        'subcategory', subcategory,
                        'service', service,
                        'state', state,
                        'criticality', criticality,
                        'assignment_group', assignment_group
                    ),
                    embedding
                FROM incident.incidents
                WHERE embedding IS NOT NULL
                ON CONFLICT (source_type, source_id)
                DO UPDATE SET
                    title = EXCLUDED.title,
                    chunk_text = EXCLUDED.chunk_text,
                    metadata = EXCLUDED.metadata,
                    embedding = EXCLUDED.embedding;
                """
            )
            kb_inc_synced = cur.rowcount
            conn.commit()
            logger.info(f"Synced {kb_inc_synced} incident chunks into incident.kb_chunks")

    return {
        "sop_embedded": sop_embedded,
        "incidents_embedded": inc_embedded,
        "kb_incidents_synced": kb_inc_synced,
    }


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s]: %(message)s")
    summary = seed_sops_and_kb(reembed_incidents=True)
    print("KB Seed Summary:", summary)
