import os
import logging
from functools import lru_cache
from typing import List, Optional

from dotenv import load_dotenv
from google import genai
from google.genai import types

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

logger = logging.getLogger("incident_backend.gemini_client")

VERTEX_PROJECT = os.getenv("GOOGLE_CLOUD_PROJECT", "project-f05a094b-17fb-4b57-b4e")
VERTEX_LOCATION = os.getenv("GOOGLE_CLOUD_LOCATION", "asia-south1")
VOICE_MODEL = os.getenv("GEMINI_VOICE_MODEL", "gemini-3.8-live")
CHAT_MODEL = os.getenv("GEMINI_CHAT_MODEL", "gemini-3.5-flash")
EMBED_MODEL = os.getenv("GEMINI_EMBED_MODEL", "gemini-embedding-001")
EMBED_DIM = int(os.getenv("EMBED_DIM", "768"))


@lru_cache(maxsize=4)
def get_genai_client(location: Optional[str] = None) -> genai.Client:
    """Return a cached Vertex AI GenAI client pinned to asia-south1 by default."""
    target_location = location or VERTEX_LOCATION
    logger.info(f"Initializing Vertex AI client (project={VERTEX_PROJECT}, location={target_location})")
    return genai.Client(
        vertexai=True,
        project=VERTEX_PROJECT,
        location=target_location,
    )


def generate_text(
    prompt: str,
    system_instruction: Optional[str] = None,
    temperature: float = 0.1,
    max_output_tokens: int = 700,
    model: Optional[str] = None,
    thinking_budget: int = 0,
) -> str:
    """Generate text using Vertex AI Gemini (asia-south1) without any local LLM."""
    client = get_genai_client()
    config = types.GenerateContentConfig(
        temperature=temperature,
        max_output_tokens=max_output_tokens,
        system_instruction=system_instruction,
        thinking_config=types.ThinkingConfig(thinking_budget=thinking_budget),
    )
    response = client.models.generate_content(
        model=model or CHAT_MODEL,
        contents=prompt,
        config=config,
    )
    return (response.text or "").strip()


def generate_embedding(text: str, task_type: str = "RETRIEVAL_QUERY") -> List[float]:
    """Generate a single 768-dim embedding via Vertex AI gemini-embedding-001."""
    client = get_genai_client()
    res = client.models.embed_content(
        model=EMBED_MODEL,
        contents=text,
        config=types.EmbedContentConfig(
            output_dimensionality=EMBED_DIM,
            task_type=task_type,
        ),
    )
    return list(res.embeddings[0].values)


def generate_embeddings_batch(
    texts: List[str],
    task_type: str = "RETRIEVAL_DOCUMENT",
    batch_size: int = 50,
) -> List[List[float]]:
    """Batch-generate 768-dim embeddings via Vertex AI gemini-embedding-001."""
    client = get_genai_client()
    all_vectors: List[List[float]] = []

    for idx in range(0, len(texts), batch_size):
        chunk = texts[idx : idx + batch_size]
        res = client.models.embed_content(
            model=EMBED_MODEL,
            contents=chunk,
            config=types.EmbedContentConfig(
                output_dimensionality=EMBED_DIM,
                task_type=task_type,
            ),
        )
        for emb in res.embeddings:
            all_vectors.append(list(emb.values))

    return all_vectors
