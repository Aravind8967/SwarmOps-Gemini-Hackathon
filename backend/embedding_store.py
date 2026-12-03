import logging
from sop_kb import seed_sops_and_kb

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s]: %(message)s")
logger = logging.getLogger("incident_backend.embedding_store")


def main():
    logger.info("Re-embedding incidents and seeding SRE SOPs with Vertex AI gemini-embedding-001 (768d)...")
    summary = seed_sops_and_kb(reembed_incidents=True)
    logger.info(f"Embedding store sync complete: {summary}")
    print(f"Embedding store sync complete: {summary}")


if __name__ == "__main__":
    main()
