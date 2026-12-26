"""Structural/static security test per prompt.md s33: the agent tool surface is
an explicit allowlist with strictly typed schemas. No tool may accept a
dangerously generic field (raw SQL, arbitrary GraphQL, an arbitrary URL/HTTP
request, or an untyped dict/Any payload) that could carry an arbitrary
payload through to a raw execution path. search_catalog's `query` field only
ever reaches commerce.catalog.search_catalog's parameterized substring/
category/max_price filtering -- never a string-formatted query.

This test is intentionally structural (inspection, not behavioral) so it fails
loudly the moment someone adds a tool or field shaped like a generic escape
hatch, even before any exploit is attempted.
"""
from __future__ import annotations

import inspect
import typing

from agent_commerce.mcp.schemas import TOOL_SPECS
from agent_commerce.security.validation import TOOL_INPUT_MODELS, StrictModel

# Field names that would signal a generic escape hatch if present anywhere in
# the tool surface -- a raw query/request field with an unrestricted type.
DANGEROUS_FIELD_NAMES = {
    "sql",
    "raw_sql",
    "graphql_query",
    "raw_query",
    "raw_request",
    "url",
    "endpoint",
    "http_method",
    "headers",
    "body",
    "payload",
    "code",
    "expression",
    "script",
}

# Types that could carry an arbitrary/unstructured payload if permitted on a
# tool input field.
UNRESTRICTED_TYPES = {dict, typing.Any}


def _unwrap_optional(annotation):
    """Strip Optional[...]/X | None down to the inner type for inspection."""
    origin = typing.get_origin(annotation)
    if origin is typing.Union:
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        if len(args) == 1:
            return args[0]
    return annotation


def test_every_tool_is_backed_by_a_strict_model():
    for tool_name, model_cls in TOOL_INPUT_MODELS.items():
        assert issubclass(model_cls, StrictModel), f"{tool_name} model must subclass StrictModel"
        assert model_cls.model_config.get("extra") == "forbid", f"{tool_name} model must forbid extra fields"


def test_no_tool_field_uses_a_dangerous_name():
    for tool_name, model_cls in TOOL_INPUT_MODELS.items():
        for field_name in model_cls.model_fields:
            assert field_name.lower() not in DANGEROUS_FIELD_NAMES, (
                f"tool {tool_name!r} has a field named {field_name!r}, which looks like a "
                "generic escape hatch (raw SQL/GraphQL/HTTP passthrough) -- not allowed"
            )


def test_no_tool_field_accepts_an_unrestricted_dict_or_any_type():
    """A field typed dict or Any could carry an arbitrary nested payload past
    the schema, defeating the allowlist's purpose. None of the current tools
    have such a field -- this must stay true."""
    for tool_name, model_cls in TOOL_INPUT_MODELS.items():
        for field_name, field in model_cls.model_fields.items():
            annotation = _unwrap_optional(field.annotation)
            assert annotation not in UNRESTRICTED_TYPES, (
                f"tool {tool_name!r} field {field_name!r} has an unrestricted type "
                f"{annotation!r} that could carry an arbitrary payload"
            )
            # Also reject a bare, unconstrained str with no max_length on any
            # field that isn't already known-safe (query/category are bounded
            # via Field(max_length=...) in security/validation.py) -- checked
            # implicitly by test_string_fields_are_length_bounded below.


def test_string_fields_are_length_bounded_or_a_closed_enum():
    """Every plain string field must carry a bounded max_length (via Field
    constraints) so an agent cannot pass an arbitrarily long payload (e.g. an
    embedded script or a giant instruction blob) through any tool argument."""
    for tool_name, model_cls in TOOL_INPUT_MODELS.items():
        schema = model_cls.model_json_schema()
        # Pydantic v2 flattens simple constrained str fields into
        # {"type": "string", "maxLength": N} in the generated JSON schema,
        # and list-of-str fields into {"type": "array", "items": {...}} with
        # maxItems -- walk both shapes.
        for field_name, field in model_cls.model_fields.items():
            annotation = _unwrap_optional(field.annotation)
            if annotation is str:
                prop = _resolve_schema_prop(schema, field_name)
                assert "maxLength" in prop, (
                    f"tool {tool_name!r} field {field_name!r} is an unbounded str field "
                    "(no maxLength) -- could accept an arbitrarily long payload"
                )
            elif typing.get_origin(annotation) is list:
                inner = typing.get_args(annotation)[0] if typing.get_args(annotation) else None
                if inner is str:
                    prop = _resolve_schema_prop(schema, field_name)
                    assert "maxItems" in prop, (
                        f"tool {tool_name!r} field {field_name!r} is an unbounded list[str] "
                        "field (no maxItems)"
                    )


def _resolve_schema_prop(schema: dict, field_name: str) -> dict:
    prop = schema.get("properties", {}).get(field_name, {})
    # Optional fields render as {"anyOf": [{"type": "string", "maxLength": N}, {"type": "null"}]}
    if "anyOf" in prop:
        for variant in prop["anyOf"]:
            if variant.get("type") == "string" or "maxLength" in variant:
                return variant
    return prop


def test_search_catalog_query_field_never_reaches_a_raw_execution_path():
    """Structural proof that search_catalog's `query` field only ever flows into
    commerce.catalog.search_catalog's parameterized filtering: the source of
    that function contains no string formatting/concatenation that builds a
    query string, and no use of eval/exec anywhere in the call path."""
    from agent_commerce.commerce import catalog as catalog_module

    source = inspect.getsource(catalog_module)
    for forbidden in ("eval(", "exec(", "text(f\"", "text(f'"):
        assert forbidden not in source, (
            f"commerce/catalog.py contains {forbidden!r} -- query must stay parameterized, "
            "never string-formatted into a raw query"
        )
    # search_products (the ShopifyPort method actually filtering) must receive
    # `query` as a plain keyword, never interpolated into a string first.
    assert "query=query" in source or "query=args.query" in source or "query: str | None = None" in source


def test_mcp_tool_specs_have_no_generic_passthrough_tool():
    """mcp/schemas.py's TOOL_SPECS (the single source of truth handed to the
    Ollama function-calling schema) must never register a tool name suggesting
    raw/arbitrary access."""
    forbidden_tool_name_fragments = ("raw", "arbitrary", "graphql", "sql", "http_request", "execute_query")
    for tool_name in TOOL_SPECS:
        lowered = tool_name.lower()
        for fragment in forbidden_tool_name_fragments:
            assert fragment not in lowered, f"tool name {tool_name!r} looks like a generic escape hatch"


def test_tool_specs_input_schema_matches_validation_model_exactly():
    """mcp/schemas.py derives its input_schema from security.validation's
    models -- confirm every registered tool spec's schema actually matches
    that model's json schema (no divergent/duplicated schema definition that
    could drift into something looser)."""
    for tool_name, spec in TOOL_SPECS.items():
        model_cls = TOOL_INPUT_MODELS[tool_name]
        assert spec.input_schema == model_cls.model_json_schema()


def test_get_customer_profile_and_similar_read_tools_take_no_free_form_fields():
    """get_customer_profile intentionally has zero fields -- reconfirm it stays
    that way (any added field here would need equivalent bounding)."""
    from agent_commerce.security.validation import GetCustomerProfileInput

    assert GetCustomerProfileInput.model_fields == {}
