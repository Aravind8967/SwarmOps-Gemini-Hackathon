import json
import logging
from datetime import datetime, timedelta, timezone

from database import CRITICALITY_LABELS, ensure_schema, get_connection
from gemini_client import generate_embeddings_batch

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s]: %(message)s")
logger = logging.getLogger("incident_backend.seed_recent")

IST = timezone(timedelta(hours=5, minutes=30))

NEW_INCIDENTS = [
    ("INC20260501", "Kubernetes payment-api pod CrashLoopBackOff (Exit 137)", "Container", "Kubernetes", "Kubernetes Platform", "Platform Engineering", "Arjun Menon", 1, "Open", "2026-12-01 09:15:00+05:30", "2026-12-02 11:20:00+05:30", None, None, "Memory usage spiked above 2Gi limit during peak UPI checkout traffic.", "Investigating heap dump; temporary HPA minReplicas raised to 6."),
    ("INC20260502", "PostgreSQL primary connection pool saturation on checkout-db", "Software", "Database", "Payments API", "Application Engineering", "Kavya Reddy", 1, "In Progress", "2026-12-01 11:30:00+05:30", "2026-12-04 10:05:00+05:30", None, None, "Active connections hit 98% of max_connections due to idle-in-transaction workers.", "Terminated 18 idle sessions and tuned PgBouncer pool_size."),
    ("INC20260503", "AWS EC2 worker node i-0a91f unreachable in ap-south-1b", "Cloud", "Compute", "Compute Platform", "Cloud Operations", "Vikram Singh", 2, "Closed", "2026-12-01 14:10:00+05:30", "2026-12-01 16:40:00+05:30", "Underlying AWS hypervisor hardware degradation failed system status check.", "Stopped and restarted EC2 instance to migrate to healthy host; verified node Ready.", "Hardware host migration completed per SOP-EC2-03."),
    ("INC20260504", "Redis session cluster eviction storm causing login drops", "Cloud", "Cache", "Cloud Infrastructure", "Cloud Operations", "Priya Nair", 1, "Closed", "2026-12-02 08:45:00+05:30", "2026-12-02 10:15:00+05:30", "Unbounded session keys without TTL exhausted 16GB shard memory.", "Applied volatile-lru policy, flushed stale keys, and added 24h TTL on session tokens.", "Redis eviction storm stabilized per SOP-CACHE-04."),
    ("INC20260505", "CI/CD ArgoCD canary deployment failing HTTP 5xx budget", "DevOps", "Deployment", "CI/CD Platform", "DevOps Engineering", "Rohan Kumar", 2, "Closed", "2026-12-02 13:20:00+05:30", "2026-12-02 14:05:00+05:30", "New container image v2.18.4 introduced null pointer on /v2/orders.", "Executed automated ArgoCD rollback to v2.18.3 digest and blocked promotion.", "Canary rolled back within 12 minutes per SOP-CICD-05."),
    ("INC20260506", "Ingress TLS certificate expiry warning on api.swarmops.in", "DevOps", "Security", "Release Platform", "DevOps Engineering", "Neha Patel", 2, "Pending", "2026-12-02 17:00:00+05:30", "2026-12-04 09:30:00+05:30", None, None, "cert-manager ACME DNS-01 challenge throttled by DNS provider rate limit.", "Waiting for Route53 IAM token refresh before re-triggering cert renewal."),
    ("INC20260507", "Authentication Service 504 Gateway Timeout from Token Signer", "Software", "API", "Authentication Service", "Application Engineering", "Aarav Sharma", 1, "In Progress", "2026-12-03 09:05:00+05:30", "2026-12-05 11:45:00+05:30", None, None, "Downstream JWKS cache miss storm triggered 60s upstream ingress timeouts.", "Enabled circuit breaker fallback and increased JWKS cache TTL to 15m."),
    ("INC20260508", "Object Storage S3 pre-signed URL signature mismatch errors", "Cloud", "Storage", "Object Storage", "Cloud Operations", "Meera Joshi", 3, "Closed", "2026-12-03 12:15:00+05:30", "2026-12-03 13:50:00+05:30", "Clock skew on two legacy ingestion VMs caused AWS SignatureV4 rejection.", "Restarted chrony NTP sync across ingestion fleet and verified 200 OK uploads.", "NTP drift corrected across all ingestion nodes."),
    ("INC20260509", "Ingress Gateway Envoy high tail latency (p99 > 2.4s)", "Container", "Networking", "Ingress Gateway", "Platform Engineering", "Rahul Mehta", 2, "Open", "2026-12-03 15:40:00+05:30", "2026-12-05 14:10:00+05:30", None, None, "Upstream retry storm amplifying load during partial AZ packet loss.", "Evaluating circuit-breaker maxRetries=1 cap across Envoy VirtualServices."),
    ("INC20260510", "Observability Prometheus TSDB WAL corruption on metrics-01", "DevOps", "Monitoring", "Observability Platform", "DevOps Engineering", "Sneha Iyer", 3, "Closed", "2026-12-03 18:20:00+05:30", "2026-12-03 20:10:00+05:30", "Abrupt spot node preemption left partial WAL segment unreadable.", "Cleared corrupt WAL segment, restarted StatefulSet, and enabled remote-write buffer.", "Prometheus scraping resumed with zero alert gaps."),
    ("INC20260511", "Reporting Service OOM during nightly PDF batch export", "Software", "Batch", "Reporting Service", "Application Engineering", "Aditya Shah", 3, "Pending", "2026-12-04 01:30:00+05:30", "2026-12-05 09:00:00+05:30", None, None, "Unpaginated SQL cursor loaded 450k rows into worker memory.", "Awaiting QA sign-off on streaming cursor patch before rollout."),
    ("INC20260512", "Container Platform Docker image pull rate limit (429) in staging", "Container", "Registry", "Container Platform", "Platform Engineering", "Ananya Rao", 3, "Closed", "2026-12-04 08:15:00+05:30", "2026-12-04 09:45:00+05:30", "Staging nodes pulled public base images bypassing local Artifact Registry mirror.", "Configured containerd registry mirror and imagePullSecrets across staging.", "Registry mirror enforced via Kyverno policy."),
    ("INC20260513", "Identity Service OIDC token refresh latency spike in asia-south1", "Cloud", "IAM", "Identity Service", "Cloud Operations", "Aravind Chindi", 2, "In Progress", "2026-12-04 10:50:00+05:30", "2026-12-06 10:15:00+05:30", None, None, "Redis token introspection cache hit rate dropped from 99% to 61%.", "Warming secondary cache replica in Mumbai region."),
    ("INC20260514", "Customer API GraphQL N+1 query degrading DB CPU to 94%", "Software", "Performance", "Customer API", "Application Engineering", "Kavya Reddy", 2, "Open", "2026-12-04 14:05:00+05:30", "2026-12-06 11:30:00+05:30", None, None, "Recent resolver release bypassed DataLoader batching for order history.", "Preparing hotfix PR to restore DataLoader batching."),
    ("INC20260515", "Source Control GitLab runner queue backlog > 180 jobs", "DevOps", "CI/CD", "Source Control", "DevOps Engineering", "Rohan Kumar", 3, "Closed", "2026-12-04 16:45:00+05:30", "2026-12-04 18:10:00+05:30", "Autoscaler IAM role lacked permission to provision spot runners after policy edit.", "Restored ec2:RunInstances permission and scaled runner pool to 24.", "Backlog cleared in 25 minutes."),
    ("INC20260516", "Application Runtime Node.js event loop lag > 900ms on edge-gw", "Container", "Runtime", "Application Runtime", "Platform Engineering", "Arjun Menon", 2, "In Progress", "2026-12-05 09:20:00+05:30", "2026-12-06 12:00:00+05:30", None, None, "Synchronous JSON schema compilation inside request handler path.", "Moving schema compilation to startup cache; testing canary pod."),
    ("INC20260517", "Kubernetes CoreDNS UDP conntrack table exhaustion", "Container", "DNS", "Kubernetes Platform", "Platform Engineering", "Rahul Mehta", 1, "Closed", "2026-12-05 11:10:00+05:30", "2026-12-05 12:45:00+05:30", "High microservice DNS lookup rate saturated nf_conntrack_max on 3 nodes.", "Enabled NodeLocal DNSCache DaemonSet and raised nf_conntrack_max to 262144.", "DNS resolution timeouts dropped to zero."),
    ("INC20260518", "Cloud Infrastructure NAT Gateway port allocation errors", "Cloud", "Network", "Cloud Infrastructure", "Cloud Operations", "Vikram Singh", 2, "Pending", "2026-12-05 14:30:00+05:30", "2026-12-06 09:20:00+05:30", None, None, "Outbound webhook burst exhausted 64k ephemeral SNAT ports on single NAT GW.", "Scheduled change window to attach secondary Elastic IP to NAT Gateway."),
    ("INC20260519", "Payments API idempotency key deadlock on concurrent retries", "Software", "Database", "Payments API", "Application Engineering", "Aarav Sharma", 1, "Open", "2026-12-05 17:15:00+05:30", "2026-12-06 15:40:00+05:30", None, None, "Two concurrent mobile retries locked the same invoice row in opposite order.", "Analyzing pg_blocking_pids trace; preparing deterministic row lock order."),
    ("INC20260520", "Release Platform Helm chart lint failure blocking Sunday release", "DevOps", "Release", "Release Platform", "DevOps Engineering", "Neha Patel", 4, "Closed", "2026-12-05 20:00:00+05:30", "2026-12-05 21:05:00+05:30", "Deprecated PodDisruptionBudget policy/v1beta1 API version in chart.", "Updated PDB manifest to policy/v1 and re-ran Helm release pipeline.", "Release train unblocked."),
    ("INC20260521", "Kubernetes GPU inference pod Pending due to node taint mismatch", "Container", "Scheduling", "Kubernetes Platform", "Platform Engineering", "Ananya Rao", 2, "Open", "2026-12-06 08:30:00+05:30", "2026-12-06 10:10:00+05:30", None, None, "New workload lacks toleration for nvidia.com/gpu=present:NoSchedule.", "Reviewing deployment tolerations with ML platform team."),
    ("INC20260522", "Compute Platform EBS gp3 volume burst IOPS throttling on db-rep-02", "Cloud", "Storage", "Compute Platform", "Cloud Operations", "Priya Nair", 2, "In Progress", "2026-12-06 09:45:00+05:30", "2026-12-06 13:15:00+05:30", None, None, "Sunday analytics sync exceeded baseline 3000 IOPS.", "Provisioning IOPS bump to 8000 via Terraform module."),
    ("INC20260523", "Authentication Service MFA SMS webhook timeout (Twilio 502)", "Software", "Integration", "Authentication Service", "Application Engineering", "Aditya Shah", 2, "Pending", "2026-12-06 11:00:00+05:30", "2026-12-06 14:25:00+05:30", None, None, "Upstream SMS carrier experiencing intermittent gateway 502s.", "Failover to secondary OTP provider queued; monitoring carrier status."),
    ("INC20260524", "Observability Grafana Alertmanager Slack webhook 429 throttle", "DevOps", "Alerting", "Observability Platform", "DevOps Engineering", "Sneha Iyer", 3, "Closed", "2026-12-06 12:20:00+05:30", "2026-12-06 13:05:00+05:30", "Alert grouping interval misconfigured to 5s during pod restart wave.", "Increased group_wait=30s and repeat_interval=1h in Alertmanager config.", "Alert delivery restored without rate limiting."),
    ("INC20260525", "Customer API Redis read-replica replication lag > 45 seconds", "Software", "Cache", "Customer API", "Application Engineering", "Meera Joshi", 1, "Open", "2026-12-06 15:10:00+05:30", "2026-12-06 16:45:00+05:30", None, None, "Heavy LUA script execution on primary blocked replication stream.", "Auditing slowlog commands on primary Redis shard."),
    ("INC20260526", "Ingress Gateway mTLS client cert validation error for partner webhook", "Container", "Security", "Ingress Gateway", "Platform Engineering", "Aravind Chindi", 2, "In Progress", "2026-12-06 16:30:00+05:30", "2026-12-06 18:00:00+05:30", None, None, "Partner rotated intermediate CA without updating truststore ConfigMap.", "Validating new intermediate CA bundle in staging ingress."),
    ("INC20260527", "CI/CD Pipeline artifact upload checksum mismatch to GCS", "DevOps", "Build", "CI/CD Platform", "DevOps Engineering", "Rohan Kumar", 3, "Closed", "2026-12-06 17:45:00+05:30", "2026-12-06 18:30:00+05:30", "Parallel gzip compression step wrote truncated tarball before upload.", "Added explicit sync/wait before sha256sum and GCS upload step.", "Pipeline builds green across all branches."),
    ("INC20260528", "Object Storage lifecycle rule failed to archive November cold logs", "Cloud", "Storage", "Object Storage", "Cloud Operations", "Vikram Singh", 4, "Open", "2026-12-06 19:00:00+05:30", "2026-12-06 20:15:00+05:30", None, None, "Bucket prefix filter missed trailing slash in new log partition layout.", "Updating lifecycle prefix filter rule."),
    ("INC20260529", "Application Runtime JVM Metaspace leak after dynamic plugin reload", "Container", "Runtime", "Application Runtime", "Platform Engineering", "Arjun Menon", 2, "Pending", "2026-12-06 20:30:00+05:30", "2026-12-06 21:40:00+05:30", None, None, "ClassLoader references retained by thread-local cache after hot reload.", "Testing `-XX:MaxMetaspaceSize=512m` + WeakReference fix."),
    ("INC20260530", "Identity Service SAML assertion clock skew failure for EU tenant", "Cloud", "IAM", "Identity Service", "Cloud Operations", "Kavya Reddy", 3, "Closed", "2026-12-06 21:50:00+05:30", "2026-12-06 22:35:00+05:30", "Tenant IdP NotBefore timestamp drifted 90s ahead of strict 60s skew window.", "Expanded SAML allowed clock skew to 180s and verified SSO login.", "Tenant SSO logins verified normal."),
]


def main():
    ensure_schema()
    inserted_rows = []

    with get_connection() as conn:
        with conn.cursor() as cur:
            for item in NEW_INCIDENTS:
                if len(item) == 14:
                    (
                        inc_id, short_desc, cat, subcat, service, group_name,
                        assigned_to, crit, state, opened_at, updated_at,
                        rca, resolution, initial_note,
                    ) = item
                    desc = f"{short_desc}. {rca or ''} {resolution or ''}".strip()
                else:
                    (
                        inc_id, short_desc, cat, subcat, service, group_name,
                        assigned_to, crit, state, opened_at, updated_at,
                        rca, resolution, desc, initial_note,
                    ) = item
                crit_desc = CRITICALITY_LABELS[crit]
                closed_at = updated_at if state == "Closed" else None
                closed_by = assigned_to if state == "Closed" else None
                doc_text = (
                    f"Incident ID: {inc_id}\nProblem: {short_desc}\nDescription: {desc}\n"
                    f"Category: {cat} > {subcat}\nService: {service}\nAssignment Group: {group_name}\n"
                    f"Criticality: {crit_desc}\nState: {state}\n"
                    f"Root Cause: {rca or 'Not available'}\nResolution: {resolution or 'Not available'}"
                )

                cur.execute(
                    """
                    INSERT INTO incident.incidents (
                        incident_id, short_description, description, category, subcategory,
                        assignment_group, assigned_to, criticality, criticality_description,
                        state, opened_at, closed_at, opened_by, closed_by, resolution,
                        root_cause_analysis, service, document_text, created_at, updated_at
                    )
                    VALUES (
                        %s, %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s::timestamptz, %s::timestamptz, %s, %s, %s,
                        %s, %s, %s, %s::timestamptz, %s::timestamptz
                    )
                    ON CONFLICT (incident_id) DO UPDATE SET
                        created_at = EXCLUDED.created_at,
                        updated_at = EXCLUDED.updated_at,
                        opened_at = EXCLUDED.opened_at,
                        closed_at = EXCLUDED.closed_at
                    RETURNING incident_id;
                    """,
                    (
                        inc_id, short_desc, desc, cat, subcat,
                        group_name, assigned_to, crit, crit_desc,
                        state, opened_at, closed_at, "Monitoring Alert", closed_by, resolution,
                        rca, service, doc_text, opened_at, updated_at,
                    ),
                )
                inserted_rows.append((inc_id, short_desc, doc_text, cat, subcat, service, state, crit, group_name))

                # Seed an initial worknote if none exists for this ticket yet
                cur.execute("SELECT 1 FROM incident.incident_worknotes WHERE incident_id = %s LIMIT 1;", (inc_id,))
                if not cur.fetchone():
                    note_type = "RESOLUTION" if state == "Closed" else "WORKAROUND"
                    cur.execute(
                        """
                        INSERT INTO incident.incident_worknotes
                            (incident_id, note_type, state_at_entry, reason, worknote, author, created_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s::timestamptz);
                        """,
                        (
                            inc_id,
                            note_type,
                            state,
                            f"Ticket logged in {state} state",
                            initial_note,
                            assigned_to,
                            updated_at,
                        ),
                    )
            conn.commit()

            # Embed all 30 new tickets in one batch using Vertex AI gemini-embedding-001 (768d)
            texts = [r[2] for r in inserted_rows]
            vectors = generate_embeddings_batch(texts, task_type="RETRIEVAL_DOCUMENT", batch_size=30)
            for (inc_id, title, doc_text, cat, subcat, service, state, crit, group_name), vec in zip(inserted_rows, vectors):
                cur.execute(
                    "UPDATE incident.incidents SET embedding = %s WHERE incident_id = %s;",
                    (vec, inc_id),
                )
                cur.execute(
                    """
                    INSERT INTO incident.kb_chunks (source_type, source_id, title, chunk_text, metadata, embedding)
                    VALUES ('INCIDENT', %s, %s, %s, %s::jsonb, %s)
                    ON CONFLICT (source_type, source_id) DO UPDATE SET
                        title = EXCLUDED.title,
                        chunk_text = EXCLUDED.chunk_text,
                        metadata = EXCLUDED.metadata,
                        embedding = EXCLUDED.embedding;
                    """,
                    (
                        inc_id,
                        title,
                        doc_text,
                        json.dumps({
                            "category": cat,
                            "subcategory": subcat,
                            "service": service,
                            "state": state,
                            "criticality": crit,
                            "assignment_group": group_name,
                        }),
                        vec,
                    ),
                )
            conn.commit()
    print(f"Seeded {len(inserted_rows)} new incidents (2026-12-01 through Sunday 2026-12-06) with 768d embeddings & worknotes!")


if __name__ == "__main__":
    main()
