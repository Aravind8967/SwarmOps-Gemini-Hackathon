import json
import logging
import os
from psycopg2.extras import execute_batch

from database import ensure_schema, get_connection
from sop_kb import seed_sops_and_kb

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s]: %(message)s")
logger = logging.getLogger("incident_backend.load_data")

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
JSON_FILE = os.path.join(SCRIPT_DIR, "incident_management_500.json")
if not os.path.exists(JSON_FILE):
    JSON_FILE = os.path.join(os.path.dirname(SCRIPT_DIR), "incident_management_500.json")


def build_document_text(incident):
    return f"""
Incident ID: {incident["incident_id"]}

Problem:
{incident["short_description"]}

Description:
{incident["description"]}

Category:
{incident["category"]}

Subcategory:
{incident["subcategory"]}

Assignment Group:
{incident["assignment_group"]}

Service:
{incident["service"]}

Criticality:
{incident["criticality_description"]}

State:
{incident["state"]}

Root Cause:
{incident["root_cause_analysis"] or "Not available"}

Resolution:
{incident["resolution"] or "Not available"}
""".strip()


def load_json():
    logger.info(f"Reading incident JSON data from: {JSON_FILE}")
    with open(JSON_FILE, "r", encoding="utf-8") as file:
        data = json.load(file)
    incidents = data.get("incidents")
    if not isinstance(incidents, list):
        raise ValueError("JSON does not contain an 'incidents' list")
    return data, incidents


def prepare_incident(incident):
    return (
        incident["incident_id"],
        incident["short_description"],
        incident["description"],
        incident["category"],
        incident["subcategory"],
        incident["assignment_group"],
        incident["assigned_to"],
        incident["criticality"],
        incident["criticality_description"],
        incident["state"],
        incident["opened_at"],
        incident["closed_at"],
        incident["opened_by"],
        incident["closed_by"],
        incident["resolution"],
        incident["root_cause_analysis"],
        incident["service"],
        build_document_text(incident),
    )


def insert_incidents(incidents):
    with get_connection() as connection:
        cursor = connection.cursor()
        try:
            query = """
                INSERT INTO incident.incidents (
                    incident_id, short_description, description, category, subcategory,
                    assignment_group, assigned_to, criticality, criticality_description,
                    state, opened_at, closed_at, opened_by, closed_by, resolution,
                    root_cause_analysis, service, document_text
                )
                VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s, %s
                )
                ON CONFLICT (incident_id) DO NOTHING;
            """
            rows = [prepare_incident(inc) for inc in incidents]
            execute_batch(cursor, query, rows, page_size=100)
            connection.commit()
            logger.info(f"Processed {len(rows)} incidents into database.")
        finally:
            cursor.close()


def main():
    ensure_schema()
    if os.path.exists(JSON_FILE):
        dataset, incidents = load_json()
        logger.info(f"Dataset: {dataset.get('dataset_name')} ({len(incidents)} records)")
        insert_incidents(incidents)
    else:
        logger.info("No external JSON file found; keeping existing DB incidents and syncing embeddings/SOPs.")

    summary = seed_sops_and_kb(reembed_incidents=True)
    print(f"Data & Vertex AI (gemini-embedding-001 768d) sync complete: {summary}")


if __name__ == "__main__":
    main()
