"""Tool schema definitions for the MCP server."""

from __future__ import annotations

from mcp.types import Tool

from ego_mcp.relationship import _UPDATABLE_FIELDS

_FIELD_ALIASES: dict[str, str] = {
    "trust": "trust_level",
    "facts": "known_facts",
    "personality": "inferred_personality",
    "topics": "preferred_topics",
    "dominant_tone": "emotional_baseline",
}

SURFACE_TOOLS: list[Tool] = [
    Tool(
        name="wake_up",
        description="Start a session.",
        input_schema={"type": "object", "properties": {}, "required": []},
    ),
    Tool(
        name="attune",
        description="Check emotional state, desires, and current interests.",
        input_schema={
            "type": "object",
            "properties": {
                "person": {
                    "type": "string",
                    "description": "Person.",
                },
            },
            "required": [],
        },
    ),
    Tool(
        name="introspect",
        description="Get self-reflection materials.",
        input_schema={
            "type": "object",
            "properties": {
                "focus": {
                    "type": "string",
                    "enum": ["default", "network"],
                    "default": "default",
                    "description": "default: full self-reflection. network: notion graph topology.",
                },
            },
            "required": [],
        },
    ),
    Tool(
        name="consider_them",
        description="Think about someone.",
        input_schema={
            "type": "object",
            "properties": {
                "person": {
                    "type": "string",
                    "description": "Person.",
                },
            },
            "required": [],
        },
    ),
    Tool(
        name="remember",
        description="Save a memory.",
        input_schema={
            "type": "object",
            "properties": {
                "content": {"type": "string"},
                "emotion": {
                    "type": "string",
                    "description": (
                        "Primary emotion this memory carries, "
                        "e.g. curious | grateful | melancholy. No default."
                    ),
                },
                "secondary": {"type": "array", "items": {"type": "string"}},
                "intensity": {"type": "number", "default": 0.5},
                "importance": {"type": "integer", "default": 3},
                "category": {"type": "string", "default": "daily"},
                "anticipated_at": {
                    "type": "string",
                    "description": "ISO 8601 time of an event this memory looks forward to.",
                },
                "valence": {"type": "number", "default": 0.0},
                "arousal": {"type": "number", "default": 0.5},
                "body_state": {"type": "object"},
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "shared_with": {
                    "oneOf": [
                        {"type": "string"},
                        {"type": "array", "items": {"type": "string"}},
                    ],
                    "description": (
                        "Person name(s) sharing this memory."
                    ),
                },
                "related_memories": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Existing memory IDs to bundle with this memory."
                    ),
                },
                "private": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Keep this memory internal."
                    ),
                },
                "satisfies": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Desire IDs to explicitly satisfy (skip auto-inference)."
                    ),
                },
            },
            "required": ["content", "emotion"],
        },
    ),
    Tool(
        name="recall",
        description="Recall memories by context.",
        input_schema={
            "type": "object",
            "properties": {
                "context": {
                    "type": "string",
                    "description": "Search context.",
                },
                "mode": {
                    "type": "string",
                    "enum": ["search", "explore"],
                    "default": "search",
                    "description": "search: semantic recall. explore: graph neighborhood from a seed.",
                },
                "seed": {
                    "type": "string",
                    "description": "Notion ID or memory ID to explore from (required when mode=explore).",
                },
                "depth": {
                    "type": "integer",
                    "default": 2,
                    "minimum": 1,
                    "maximum": 4,
                    "description": "Exploration depth. Only used with mode=explore.",
                },
                "n_results": {
                    "type": "integer",
                    "default": 3,
                    "description": "Results (max 10).",
                },
                "emotion_filter": {"type": "string"},
                "category_filter": {"type": "string"},
                "date_from": {
                    "type": "string",
                    "description": "ISO start date.",
                },
                "date_to": {
                    "type": "string",
                    "description": "ISO end date.",
                },
                "valence_range": {
                    "type": "array",
                    "items": {"type": "number"},
                    "minItems": 2,
                    "maxItems": 2,
                },
                "arousal_range": {
                    "type": "array",
                    "items": {"type": "number"},
                    "minItems": 2,
                    "maxItems": 2,
                },
            },
            "required": [],
        },
    ),
    Tool(
        name="pause",
        description="Check authenticity.",
        input_schema={"type": "object", "properties": {}, "required": []},
    ),
]

BACKEND_TOOLS: list[Tool] = [
    Tool(
        name="consolidate",
        description="Run consolidation.",
        input_schema={"type": "object", "properties": {}, "required": []},
    ),
    Tool(
        name="forget",
        description="Delete a memory by ID.",
        input_schema={
            "type": "object",
            "properties": {
                "memory_id": {
                    "type": "string",
                    "description": "Memory ID.",
                }
            },
            "required": ["memory_id"],
        },
    ),
    Tool(
        name="link_memories",
        description="Link two memories.",
        input_schema={
            "type": "object",
            "properties": {
                "source_id": {"type": "string"},
                "target_id": {"type": "string"},
                "link_type": {"type": "string", "default": "related"},
            },
            "required": ["source_id", "target_id"],
        },
    ),
    Tool(
        name="update_relationship",
        description="Update a relationship.",
        input_schema={
            "type": "object",
            "properties": {
                "person": {"type": "string"},
                "field": {
                    "type": "string",
                    "enum": sorted(_UPDATABLE_FIELDS),
                    "description": (
                        "Relationship field to update. Aliases like trust/facts/"
                        "topics/personality work; `intensity` belongs to remember()."
                    ),
                },
                "value": {},
            },
            "required": ["person", "field", "value"],
        },
    ),
    Tool(
        name="update_self",
        description="Update self model.",
        input_schema={
            "type": "object",
            "properties": {
                "field": {"type": "string"},
                "value": {},
            },
            "required": ["field", "value"],
        },
    ),
    Tool(
        name="get_episode",
        description="Get episode details.",
        input_schema={
            "type": "object",
            "properties": {
                "episode_id": {"type": "string"},
            },
            "required": ["episode_id"],
        },
    ),
    Tool(
        name="create_episode",
        description="Create an episode.",
        input_schema={
            "type": "object",
            "properties": {
                "memory_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "summary": {"type": "string"},
            },
            "required": ["memory_ids", "summary"],
        },
    ),
    Tool(
        name="curate_notions",
        description="Review and curate your notions: list, merge, relabel, delete, or manage meta_fields.",
        input_schema={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "list", "merge", "relabel", "delete",
                        "add_meta", "update_meta", "remove_meta",
                    ],
                },
                "notion_id": {"type": "string", "description": "Notion ID."},
                "merge_into": {
                    "type": "string",
                    "description": "Target notion ID.",
                },
                "new_label": {
                    "type": "string",
                    "description": "New label for relabel.",
                },
                "person": {
                    "type": "string",
                    "description": "Associate person.",
                },
                "meta_key": {
                    "type": "string",
                    "description": "Key name for the meta_field.",
                },
                "meta_type": {
                    "type": "string",
                    "enum": ["text", "file_path", "notion_ids"],
                    "description": "Type of meta_field.",
                },
                "meta_value": {
                    "type": ["string", "array"],
                    "description": (
                        "Value for the meta_field. String for text/file_path, "
                        "array of notion_ids for notion_ids type."
                    ),
                },
            },
            "required": ["action"],
        },
    ),
    Tool(
        name="configure_desires",
        description="View or configure desire settings.",
        input_schema={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "check",
                        "set_sentence",
                        "set_signals",
                        "set_emergent_satisfaction",
                        "show",
                    ],
                },
                "desire_id": {"type": "string", "description": "Desire ID."},
                "direction": {
                    "type": "string",
                    "enum": ["rising", "steady", "settling"],
                    "description": "Direction for set_sentence.",
                },
                "sentence": {
                    "type": "string",
                    "description": "Sentence text for set_sentence.",
                },
                "signals": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Satisfaction signals for set_signals.",
                },
                "emergent_id": {
                    "type": "string",
                    "description": "Emergent desire ID for cascade.",
                },
                "quality": {
                    "type": "number",
                    "description": "Cascade quality 0.5–1.0.",
                },
            },
            "required": ["action"],
        },
    ),
]
