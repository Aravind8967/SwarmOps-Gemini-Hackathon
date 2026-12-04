import logging
import re

from database import ConversationInterface, SQLInterface, VectorInterface
from default_prompts import MANAGER_PROMPT
from gemini_client import generate_text

logger = logging.getLogger("incident_backend.manager")

sql_interface = SQLInterface()
vector_interface = VectorInterface()
conversation = ConversationInterface()


class Manager:
    """Text-chat router backed by Vertex AI Gemini (asia-south1), zero local LLMs."""

    def classify_query(self, user_question, history):
        """Route a user question to SQL, VECTOR, FOLLOW_UP, GENERAL, or INVALID."""
        conversation_context = "".join(
            f"{message['role'].upper()}: {message['content']}\n" for message in history
        )
        logger.info(f"Classifying query context length: {len(history)} messages")

        if re.search(r"\bINC\d+\b", user_question, re.IGNORECASE) and not any(
            w in user_question.lower()
            for w in ["its", "it", "that", "this", "when", "who", "state", "status"]
        ):
            if not any(
                word in user_question.lower()
                for word in ["delete", "update", "drop", "truncate", "insert"]
            ):
                return "SQL"

        try:
            prompt = (
                f"Previous conversation (last 5 messages):\n{conversation_context}\n"
                f"Current question:\n{user_question}"
            )
            raw_result = generate_text(
                prompt=prompt,
                system_instruction=MANAGER_PROMPT,
                temperature=0.0,
                max_output_tokens=30,
            ).upper()
            match = re.search(r"\b(SQL|VECTOR|GENERAL|FOLLOW_UP|INVALID)\b", raw_result)
            if match:
                route = match.group(1)
                logger.info(f"Classification result: {route}")
                return route
            return "GENERAL"
        except Exception as e:
            logger.error(f"Error during Gemini classification: {e}")
            return "GENERAL"

    def rewrite_follow_up(self, question, history):
        """Resolve pronouns and implicit references into a standalone query using chat history."""
        conversation_context = "".join(
            f"{message['role'].upper()}: {message['content']}\n" for message in history
        )
        system_prompt = (
            "You are an expert query contextualizer. Rewrite the follow-up question into a "
            "self-contained standalone question by replacing ambiguous pronouns ('it', 'its', "
            "'this incident', 'those') with the exact Incident ID or topic from the conversation. "
            "Do NOT answer the question or output code blocks. Return ONLY the rewritten question."
        )
        try:
            rewritten = generate_text(
                prompt=f"Previous conversation:\n{conversation_context}\nFollow-up question: {question}\nStandalone question:",
                system_instruction=system_prompt,
                temperature=0.0,
                max_output_tokens=100,
            )
            rewritten = re.sub(r"```.*?\n", "", rewritten).replace("```", "").strip()
            return rewritten or question
        except Exception as e:
            logger.error(f"Error rewriting follow-up: {e}")
            return question

    def follow_up(self, question, history):
        """Rewrite a contextual follow-up question and dispatch it to SQL, KB vector search, or general chat."""
        standalone_q = self.rewrite_follow_up(question, history)
        sub_route = self.classify_query(standalone_q, [])
        if (
            sub_route == "SQL"
            or "incident" in standalone_q.lower()
            or re.search(r"\bINC\d+\b", standalone_q, re.I)
            or any(w in standalone_q.lower() for w in ["count", "how many", "who opened", "when opened"])
        ):
            raw_result = sql_interface.sql_assistent(standalone_q)
            cites = vector_interface.citations_from_sql_rows(raw_result, limit=3)
            if not cites:
                cites, _ = vector_interface.search_kb_chunks_balanced(
                    standalone_q, limit=3, similarity_threshold=0.20
                )
            return self.draft_answer(standalone_q, raw_result), cites
        if sub_route == "VECTOR":
            citations, all_matches = vector_interface.search_kb_chunks_balanced(
                standalone_q, limit=3, similarity_threshold=0.20
            )
            return self.draft_answer(standalone_q, all_matches), citations
        if sub_route == "GENERAL":
            return self.general(standalone_q), []
        raw_result = sql_interface.sql_assistent(standalone_q)
        return self.draft_answer(standalone_q, raw_result), vector_interface.citations_from_sql_rows(raw_result, limit=3)

    def general(self, question):
        """Answer general SRE/DevOps questions directly using Gemini 3.5 Flash."""
        try:
            return generate_text(
                prompt=question,
                system_instruction=(
                    "You are SwarmOps AI, a precise infrastructure and SRE assistant running on Vertex AI. "
                    "Respond ONLY in English (or Hinglish/Tanglish if the user wrote in Hinglish/Tanglish). "
                    "Keep answers factual, concise, and helpful."
                ),
                temperature=0.2,
                max_output_tokens=450,
            )
        except Exception as e:
            logger.error(f"Error contacting Vertex AI Gemini: {e}")
            return f"Error contacting Vertex AI Gemini: {e}"

    def draft_answer(self, question, raw_result):
        """Synthesize a concise, grounded Markdown response strictly from retrieved database/KB rows."""
        if not raw_result:
            return "No relevant incident or SOP data found in the database matching your query."
        try:
            return generate_text(
                prompt=f"Question: {question}\nDatabase / KB Result: {raw_result}",
                system_instruction=(
                    "You are SwarmOps AI, a precise infrastructure engineering assistant. "
                    "Respond ONLY in English (or Hinglish/Tanglish if the user wrote in Hinglish/Tanglish). "
                    "Use ONLY the provided database/KB results to write a concise, well-formatted Markdown answer. "
                    "Cite exact incident IDs (e.g. INC20260465) or SOP IDs (e.g. SOP-K8S-01) when present. "
                    "Do NOT hallucinate details."
                ),
                temperature=0.1,
                max_output_tokens=500,
            )
        except Exception as e:
            logger.error(f"Error drafting answer with Gemini: {e}")
            return f"Error drafting answer: {e}"

    def chat(self, user_id, question, conversation_id=None):
        """Classify, execute, persist, and return (answer, route, citations) for a text chat turn."""
        history = conversation.get_last_messages(user_id, limit=5, conversation_id=conversation_id)
        route = self.classify_query(question, history)
        citations = []

        if route == "SQL":
            raw_result = sql_interface.sql_assistent(question)
            citations = vector_interface.citations_from_sql_rows(raw_result, limit=3)
            if not citations:
                citations, _ = vector_interface.search_kb_chunks_balanced(
                    question, limit=3, similarity_threshold=0.20
                )
            answer = (
                "No relevant incident data found in the database matching your query."
                if not raw_result
                else self.draft_answer(question, raw_result)
            )
        elif route == "VECTOR":
            citations, all_matches = vector_interface.search_kb_chunks_balanced(
                question, limit=3, similarity_threshold=0.20
            )
            answer = (
                "No matching SOPs or historical incidents found."
                if not all_matches
                else self.draft_answer(question, all_matches)
            )
        elif route == "GENERAL":
            answer = self.general(question)
        elif route == "FOLLOW_UP":
            answer, citations = self.follow_up(question, history)
        elif route == "INVALID":
            answer = (
                "Text chat is read-only for safety. To propose and safely apply incident updates "
                "with before/after diff review and audit rollback, press Alt+M to speak or ask the Live Voice Copilot."
            )
        else:
            answer = "Unknown route. Please refine your question."

        conversation.save_message(
            user_id,
            "user",
            question,
            conversation_id=conversation_id,
            source="text",
        )
        conversation.save_message(
            user_id,
            "assistant",
            answer,
            conversation_id=conversation_id,
            source="text",
            route=route,
        )
        return answer, route, citations
