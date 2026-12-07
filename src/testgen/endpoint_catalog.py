from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Any

import yaml

from .models import Requirement


class EndpointCatalogError(ValueError):
    """Raised when the OpenAPI catalog cannot resolve an entity or route."""


HTTP_METHODS = {"get", "post", "put", "patch", "delete"}
ENTITY_PATHS = {
    "owners": ("/owners",),
    "pets": ("/pets",),
    "visits": ("/visits",),
    "vets": ("/vets",),
    "specialties": ("/specialties",),
    "pettypes": ("/pettypes",),
    "users": ("/users",),
}


def _plain(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text.casefold())
    return "".join(char for char in normalized if not unicodedata.combining(char))


def entity_for_requirement(requirement: Requirement) -> str:
    """Map requirement wording and source schema to an OpenAPI entity group."""
    text = _plain(" ".join((requirement.source_dans_le_depot, requirement.original_requirement)))
    rules = (
        ("visits", ("visitfields", "visit.date", "visite", "visits")),
        ("specialties", ("specialty", "specialite")),
        ("pettypes", ("pettype", "type d'animal", "type d animal")),
        ("vets", ("vetfields", "veterinarian", "veterinaire")),
        ("users", ("user.username", "user.password", "role.name", "role_", "nom d'utilisateur", "mot de passe", "role")),
        ("owners", ("ownerfields", "owner.", "proprietaire")),
        ("pets", ("petfields", "petagevalidator", "date de naissance", "animal", "pet")),
    )
    for entity, terms in rules:
        if any(_plain(term) in text for term in terms):
            return entity
    raise EndpointCatalogError(f"Entite OpenAPI introuvable pour {requirement.requirement_id}.")


class EndpointCatalog:
    """Small, requirement-filterable view of paths from an OpenAPI YAML document."""

    def __init__(self, openapi_path: str | Path):
        self.path = Path(openapi_path)
        try:
            self.document = yaml.safe_load(self.path.read_text(encoding="utf-8-sig"))
        except (OSError, yaml.YAMLError) as exc:
            raise EndpointCatalogError(f"Impossible de lire OpenAPI: {exc}") from exc
        if not isinstance(self.document, dict) or not isinstance(self.document.get("paths"), dict):
            raise EndpointCatalogError("Le document OpenAPI ne contient pas d'objet paths.")
        self._schemas = self.document.get("components", {}).get("schemas", {})
        self._endpoints = self._read_endpoints()

    def _resolve_ref(self, reference: str) -> dict[str, Any]:
        if not reference.startswith("#/components/schemas/"):
            raise EndpointCatalogError(f"Reference de schema non prise en charge: {reference}")
        name = reference.rsplit("/", 1)[-1]
        schema = self._schemas.get(name)
        if not isinstance(schema, dict):
            raise EndpointCatalogError(f"Schema OpenAPI introuvable: {name}")
        return schema

    def _schema_details(self, schema: Any, seen: set[str] | None = None) -> tuple[dict[str, Any], set[str]]:
        if not isinstance(schema, dict):
            return {}, set()
        seen = set() if seen is None else set(seen)
        result: dict[str, Any] = {}
        fields: set[str] = set()
        if "$ref" in schema:
            ref = str(schema["$ref"])
            if ref in seen:
                return {"$ref": ref}, set()
            seen.add(ref)
            resolved, resolved_fields = self._schema_details(self._resolve_ref(ref), seen)
            result.update(resolved)
            fields.update(resolved_fields)
            result["$ref"] = ref
        for key in ("type", "format", "description", "enum", "minimum", "maximum", "minLength", "maxLength", "pattern"):
            if key in schema:
                result[key] = schema[key]
        required = schema.get("required", [])
        properties = schema.get("properties", {})
        if isinstance(properties, dict):
            field_details: dict[str, Any] = {}
            for name, property_schema in properties.items():
                details, nested_fields = self._schema_details(property_schema, seen)
                if name in required:
                    details["required"] = True
                field_details[name] = details
                fields.add(name)
                fields.update(f"{name}.{nested}" for nested in nested_fields)
            if field_details:
                result["properties"] = field_details
        all_of = schema.get("allOf", [])
        if isinstance(all_of, list):
            resolved_parts = []
            for part in all_of:
                details, part_fields = self._schema_details(part, seen)
                resolved_parts.append(details)
                fields.update(part_fields)
            if resolved_parts:
                result["allOf"] = resolved_parts
        if "items" in schema:
            item_details, item_fields = self._schema_details(schema["items"], seen)
            result["items"] = item_details
            fields.update(item_fields)
        return result, fields

    def _read_endpoints(self) -> list[dict[str, Any]]:
        endpoints: list[dict[str, Any]] = []
        for path, path_item in self.document["paths"].items():
            if not isinstance(path_item, dict):
                continue
            for method, operation in path_item.items():
                if method.lower() not in HTTP_METHODS or not isinstance(operation, dict):
                    continue
                request_body = operation.get("requestBody", {})
                content = request_body.get("content", {}) if isinstance(request_body, dict) else {}
                json_content = content.get("application/json", {}) if isinstance(content, dict) else {}
                schema = json_content.get("schema", {}) if isinstance(json_content, dict) else {}
                body_details, body_fields = self._schema_details(schema)
                properties = body_details.get("properties", {}) if isinstance(body_details, dict) else {}
                required_fields = sorted(name for name, details in properties.items()
                                         if isinstance(details, dict) and details.get("required"))
                responses = operation.get("responses", {})
                response_details = {str(status): details.get("description", "")
                                    for status, details in responses.items() if isinstance(details, dict)}
                endpoints.append({
                    "method": method.upper(),
                    "path": str(path),
                    "operation_id": operation.get("operationId", ""),
                    "summary": operation.get("summary", ""),
                    "parameters": operation.get("parameters", []),
                    "request_schema": body_details,
                    "request_fields": sorted(body_fields),
                    "required_fields": required_fields,
                    "responses": response_details,
                })
        return endpoints

    def endpoints_for_entity(self, entity: str) -> list[dict[str, Any]]:
        if entity not in ENTITY_PATHS:
            raise EndpointCatalogError(f"Entite inconnue: {entity}")
        return [endpoint for endpoint in self._endpoints
                if any(prefix in endpoint["path"].lower() for prefix in ENTITY_PATHS[entity])]

    def for_requirement(self, requirement: Requirement) -> tuple[str, list[dict[str, Any]]]:
        entity = entity_for_requirement(requirement)
        endpoints = self.endpoints_for_entity(entity)
        if not endpoints:
            raise EndpointCatalogError(f"Aucun endpoint OpenAPI pour {entity} ({requirement.requirement_id}).")
        return entity, endpoints

    def find(self, method: str, path: str, entity: str | None = None) -> dict[str, Any] | None:
        method = method.upper()
        endpoints = self._endpoints if entity is None else self.endpoints_for_entity(entity)
        return next((endpoint for endpoint in endpoints
                     if endpoint["method"] == method and endpoint["path"] == path), None)
